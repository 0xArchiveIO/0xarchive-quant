"""Reconstruct displayed order sizes from Hyperliquid L4 snapshots and diffs; no API or plotting dependencies."""
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from itertools import groupby

ZERO = Decimal(0)


class GapError(RuntimeError):
    """A missing or contradictory event/snapshot invalidates the replay."""


def dec(value):
    return Decimal(str(value))


def millis(value):
    if isinstance(value, int):
        return value
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError('Timestamp needs an explicit timezone')
    delta = stamp - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86_400 + delta.seconds) * 1000 + delta.microseconds // 1000


def utc(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def level_of(row):
    return row['side'], dec(row['price'])


def event_key(row):
    return row['block_number'], row['seq']


def ordered_blocks(rows):
    """Validate source order *before* grouping, without sorting/deduping pages."""
    def validated():
        previous = None
        for row in rows:
            key = event_key(row)
            if previous is not None and key <= previous:
                raise GapError(f'diff key {key} is not strictly after {previous}')
            previous = key
            yield row
    for block, rows_in_block in groupby(validated(), key=lambda row: row['block_number']):
        yield block, list(rows_in_block)


class Book:
    def __init__(self):
        self.levels = {}  # (side, price) -> insertion-ordered {oid: size}
        self.locations = {}
        self.removed = {}  # absent OID -> most recent removal cause
        self.echoes = defaultdict(int)
        self.tail_fallbacks = 0
        self.reprices = 0
        self.discarded_positive_updates = 0  # positive update to an order already removed
        self.location_conflicts = 0          # update whose price or side differs from the stored location
        self.negative_sizes = 0              # update with a negative size, treated as a removal

    def exceptions(self):
        """Counters of every fallback the replay took, for the summary."""
        return dict(tail_fallbacks=self.tail_fallbacks, reprices=self.reprices,
                    discarded_positive_updates=self.discarded_positive_updates,
                    location_conflicts=self.location_conflicts, negative_sizes=self.negative_sizes,
                    echoes=sum(self.echoes.values()))

    @classmethod
    def from_snapshot(cls, rows):
        book = cls()
        for row in rows:
            if row['oid'] in book.locations:
                raise GapError(f"duplicate oid in snapshot: {row['oid']}")
            book.change(level_of(row), row['oid'], 'new', dec(row['size']))
        return book

    def seen(self, oid):
        return oid in self.locations or oid in self.removed

    def drop(self, oid, cause):
        level = self.locations.pop(oid)
        orders = self.levels[level]
        previous = orders.pop(oid)
        if not orders:
            del self.levels[level]
        self.removed[oid] = cause
        return previous

    def change(self, level, oid, kind, size, before=None):
        size = dec(size)
        if not size.is_finite() or (kind == 'new' and size <= 0):
            raise GapError(f'invalid {kind} size for oid {oid}: {size}')
        if before is not None and not self.seen(before):
            raise GapError(f'insert_before references never-seen oid {before} at {level}')
        resting = self.locations.get(oid)
        if kind == 'new':
            previous = ZERO
            if resting is not None:
                previous = self.drop(oid, 'reprice')
                self.reprices += 1
            orders = self.levels.setdefault(level, {})
            if before is not None and before in orders:
                reordered = {}
                for rest, qty in orders.items():
                    if rest == before:
                        reordered[oid] = size
                    reordered[rest] = qty
                self.levels[level] = reordered
            else:
                orders[oid] = size
                self.tail_fallbacks += before is not None
            self.locations[oid] = level
            self.removed.pop(oid, None)
            return previous, size
        if kind not in ('update', 'remove'):
            raise GapError(f'invalid diff operation {kind} for oid {oid}')
        if resting is None:
            if oid not in self.removed:
                raise GapError(f'{kind} references never-seen oid {oid} at {level}')
            self.echoes[kind, self.removed[oid]] += 1
            self.discarded_positive_updates += int(kind == 'update' and size > 0)
            return ZERO, ZERO
        self.negative_sizes += int(kind == 'update' and size < 0)
        self.location_conflicts += int(kind == 'update' and level != resting)
        if kind == 'remove' or size <= 0:
            return self.drop(oid, 'remove' if kind == 'remove' else 'nonpositive_update'), ZERO
        orders = self.levels[resting]
        previous = orders[oid]
        orders[oid] = size  # no invented move on modify
        return previous, size

    def apply(self, row):
        try:
            size = row['new_size']
            if size is None and row['diff_type'] != 'remove':
                raise GapError(f"missing size on {row['diff_type']} for oid {row['oid']}")
            return self.change(level_of(row), row['oid'], row['diff_type'],
                               dec(size) if size is not None else ZERO, row.get('insert_before'))
        except GapError as exc:
            raise GapError(f'block/seq {event_key(row)}: {exc}') from exc

    def touch(self, side):
        prices = (price for s, price in self.levels if s == side)
        return (max if side == 'B' else min)(prices, default=None)


def compare(book, expected):
    """Return position-only mismatches; membership/size drift is fatal."""
    misordered = set()
    for level in book.levels.keys() | expected.levels.keys():
        actual = book.levels.get(level, {})
        want = expected.levels.get(level, {})
        if actual != want:
            missing = len(want.keys() - actual.keys())
            extra = len(actual.keys() - want.keys())
            size = sum(want[oid] != actual[oid] for oid in want.keys() & actual.keys())
            raise GapError(f'checkpoint membership/size mismatch at {level}: {missing} missing, '
                           f'{extra} extra, {size} different size(s)')
        if list(actual) != list(want):
            misordered.add(level)
    return misordered


def match_makers(trades, reductions):
    """Join exact (oid, price, event millisecond); no nearest-time guesses.

    Match only groups with one block and a complete quantity reconciliation.
    If one reduction exceeds its exact-time maker prints, tag its fill volume
    but keep the residual as cancel/modify. Multiple such reductions are ambiguous.
    """
    trade_groups, diff_groups = defaultdict(list), defaultdict(list)
    makers = [t for t in trades if t['crossed'] is False]
    for t in makers:
        trade_groups[t['bn'], t['order_id'], dec(t['price']), millis(t['timestamp'])].append(t)
    for row, delta in reductions:
        diff_groups[row['block_number'], row['oid'], dec(row['price']), millis(row['timestamp'])].append((row, delta))
    matched, matched_makers, exact_key_rows, side_agrees = {}, 0, 0, 0
    rejected = defaultdict(int)
    for key, prints in trade_groups.items():
        matching = diff_groups.get(key, ())
        if not matching:
            rejected['no_exact_key'] += len(prints)
            continue
        exact_key_rows += len(prints)
        blocks = {r['block_number'] for r, _ in matching}
        amount = sum((dec(t['size']) for t in prints), ZERO)
        reduced = sum((delta for _, delta in matching), ZERO)
        side = matching[0][0]['side']
        if len(blocks) != 1:
            reason = 'multiple_diff_blocks'
        elif {side} != {r['side'] for r, _ in matching} or any(t['side'] != side for t in prints):
            reason = 'side_disagrees'
        elif not 0 < amount <= reduced:
            reason = 'maker_quantity_exceeds_diff_or_nonpositive'
        elif amount < reduced and len(matching) != 1:
            reason = 'ambiguous_partial_allocation'
        else:
            side_agrees += len(prints)
            matched.update((event_key(r), min(amount, delta)) for r, delta in matching)
            matched_makers += len(prints)
            continue
        rejected[reason] += len(prints)
    return matched, {
        'maker_rows': len(makers), 'maker_rows_with_exact_oid_price_timestamp': exact_key_rows,
        'maker_rows_matched_by_quantity_and_unique_block': matched_makers,
        'maker_row_match_rate': matched_makers / len(makers) if makers else None,
        'matched_rows_with_same_side': side_agrees, 'rejected_maker_rows_by_reason': dict(sorted(rejected.items())),
        'size_decrease_diffs': len(reductions), 'size_decrease_diffs_with_maker_fill': len(matched),
    }


def non_negative(value):
    """Decimal of a quantity that must be finite and not negative."""
    number = dec(value)
    if not number.is_finite() or number < 0:
        raise ValueError(f'quantity must be finite and not negative: {value}')
    return number
