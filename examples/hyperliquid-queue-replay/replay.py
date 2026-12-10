"""Literal Hyperliquid L4 replay; no API or plotting dependencies."""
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
    stamp = datetime.fromisoformat(value)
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

    @classmethod
    def from_snapshot(cls, rows):
        book = cls()
        for row in rows:
            book.change(level_of(row), row['oid'], 'new', dec(row['size']))
        return book

    def change(self, level, oid, kind, size, before=None):
        size = dec(size)
        orders = self.levels.get(level, {})
        if not size.is_finite() or size < 0 or (kind == 'new' and size == 0):
            raise GapError(f'invalid {kind} size for oid {oid}: {size}')
        if kind == 'new':
            if oid in self.locations:
                raise GapError(f'new for resting oid {oid}')
            if before is not None:
                if before not in orders:
                    raise GapError(f'insert_before {before} is not resting at {level} (oid {oid})')
                reordered = {}
                for rest, qty in orders.items():
                    if rest == before:
                        reordered[oid] = size
                    reordered[rest] = qty
                orders = reordered
            else:
                orders[oid] = size
            self.levels[level] = orders
            self.locations[oid] = level
            return ZERO, size
        if kind not in ('update', 'remove') or before is not None:
            raise GapError(f'invalid diff operation {kind} for oid {oid}')
        if self.locations.get(oid) != level:
            raise GapError(f'{kind} for oid {oid} not resting at {level}')
        previous = orders[oid]
        if size == 0 or kind == 'remove':
            del orders[oid]
            del self.locations[oid]
            if not orders:
                del self.levels[level]
            return previous, ZERO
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
        trade_groups[t['order_id'], dec(t['price']), millis(t['timestamp'])].append(t)
    for row, delta in reductions:
        diff_groups[row['oid'], dec(row['price']), millis(row['timestamp'])].append((row, delta))
    matched, matched_makers, exact_key_rows, side_agrees = {}, 0, 0, 0
    for key, prints in trade_groups.items():
        matching = diff_groups.get(key, ())
        if not matching:
            continue
        exact_key_rows += len(prints)
        blocks = {r['block_number'] for r, _ in matching}
        amount = sum((dec(t['size']) for t in prints), ZERO)
        reduced = sum((delta for _, delta in matching), ZERO)
        if len(blocks) != 1 or not 0 < amount <= reduced or (amount < reduced and len(matching) != 1):
            continue
        side = matching[0][0]['side']
        side_agrees += sum(t['side'] == side for t in prints)
        matched.update((event_key(r), min(amount, delta)) for r, delta in matching)
        matched_makers += len(prints)
    return matched, {
        'maker_rows': len(makers), 'maker_rows_with_exact_oid_price_timestamp': exact_key_rows,
        'maker_rows_matched_by_quantity_and_unique_block': matched_makers,
        'maker_row_match_rate': matched_makers / len(makers) if makers else None,
        'matched_rows_with_same_side': side_agrees,
        'size_decrease_diffs': len(reductions), 'size_decrease_diffs_with_maker_fill': len(matched),
    }
