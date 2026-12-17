"""Replay signed Hyperliquid taker flow. All times are execution times in ms."""
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import unquote, urlsplit
from itertools import accumulate, groupby
from random import Random
from statistics import median
import re
import time

import msgspec as ms

import oxa

# Published window ends 2026-12-17 00:00 UTC. Defaults roll with the UTC date.
SYMBOL, DAYS, PAGE_LIMIT = "BTC", 1, 1_000
WINDOW = 60_000
THRESHOLDS = (1_000_000, 2_000_000, 3_000_000, 5_000_000)
SHUFFLES, SEED = 200, 19
CREDIT_CAP = 2_500
HOUR = 3_600_000
ZERO = Decimal(0)
PROJECTION = 'hl-v1-projection-2'
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
STAMP = re.compile(r'([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})'
                   r'(?:\.([0-9]{1,3})0*)?(Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])')

DEFINITIONS = {
    'threshold': 'Trigger level T in USD for 60 seconds of signed taker flow.',
    'per_fill': 'Signals when checking after each trade in API order.',
    'block_group': 'Signals when checking only after the final trade at each timestamp.',
    'confirmed': 'Same side and millisecond as a grouped signal; one grouped signal can match several trades.',
    'not_confirmed': 'No grouped signal; closing flow fell short of T on the signaled side.',
    'reversed': 'The grouped check signaled the opposite side at that timestamp.',
    'state_diverged': 'Closing flow still met T on that side, but only the per-trade detector had re-armed.',
    'state_diverged_same_block_rearm': 'Of those, absolute flow fell below T/2 and reached T again in this group.',
    'state_diverged_prior_block_rearm': 'Of those, the per-trade detector re-armed in an earlier group.',
    'unmatched_per_fill': 'Per-trade signals without a same-side grouped signal: not confirmed, reversed or state diverged.',
    'unmatched_pct': 'Unmatched signals as a percentage of all per-trade signals; null if none fired.',
    'unconfirmed_or_reversed_outside_band_after_expiry': 'Not confirmed or reversed with absolute flow already at or above T before trade one.',
    'block_missed': 'Grouped signals with no per-trade signal in the group.',
    'block_different_side': 'Grouped signals with only opposite-side per-trade signals in the group.',
    'pagination': {
        'naive_triggers': 'Signals if every page end also ends a group.',
        'extra': 'Additional signals by execution time and side versus complete groups.',
        'missed': 'Complete-group signals absent by time and side in the naive replay.',
        'changed_groups': 'Distinct group times with extra or missed signals.',
        'early': 'Page-end signals before the final trade, even if later confirmed.',
    },
    'shuffle': {
        'min': 'Fewest per-trade signals across shuffles.',
        'median': 'Median per-trade count across shuffles.',
        'max': 'Most per-trade signals across shuffles.',
        'changed_time_or_side': 'Shuffles changing the per-trade sequence of execution times and sides.',
        'grouped_changed_time_or_side': 'Shuffles changing the grouped sequence of execution times and sides.',
        'block_group': 'Grouped signal count in every shuffle.',
        'identical_block_events': 'Every shuffle preserved the entire grouped signal sequence.',
    },
}


class Leg(ms.Struct):
    timestamp: str
    trade_id: int
    crossed: bool
    side: str
    price: str
    size: str
    tx_hash: str | None
    order_id: int | None


class Diff(ms.Struct):
    timestamp: str
    block_number: int


class Meta(ms.Struct):
    symbol: str
    venue: str
    count: int
    has_more: bool
    next_cursor: str | None = None


class Trades(ms.Struct):
    success: bool
    meta: Meta
    data: list[Leg]


class Diffs(ms.Struct):
    success: bool
    meta: Meta
    data: list[Diff]


def validate_market(meta, symbol):
    if meta.venue.lower() != 'hyperliquid' or meta.symbol != symbol:
        raise ValueError('Page venue or symbol does not match the request')


def project(response, **kwargs):
    """Skip unknown fields during decoding, before oxa reads or caches JSON."""
    if response.status_code == 200:
        schema = Diffs if '/l2/diffs' in response.url else Trades
        page = ms.json.decode(response.content, type=schema)
        path = unquote(urlsplit(response.url).path).split('/')
        validate_market(page.meta, path[-3] if schema is Diffs else path[-1])
        response.json = lambda: ms.to_builtins(page)


class Archive(oxa.Client):
    def __init__(self, cache_dir='data/cache'):
        super().__init__(str(Path(cache_dir) / PROJECTION))
        self.session.hooks['response'].append(project)
        self.last_fetch = 0

    def batches(self, symbol, start, end, limit, *, diffs=False):
        route = f'orderbook/{symbol}/l2/diffs' if diffs else f'trades/{symbol}'
        params = dict(start=start, end=end - 1, limit=limit)
        seen = set()
        previous = start
        while True:
            if self.credits + (limit + 999) // 1000 > CREDIT_CAP:
                raise ValueError('Credit guard: choose a shorter window or a quieter day')
            delay = self.last_fetch + 0.075 - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            before = self.fetched
            body = self.get('/v1/hyperliquid/' + route, params)
            if self.fetched != before:
                self.last_fetch = time.monotonic()
            # oxa reads cache hits as ordinary JSON. Apply the wire schema again,
            # including strict integer IDs and booleans, before consuming either.
            page = ms.convert(body, type=Diffs if diffs else Trades, strict=True)
            validate_market(page.meta, symbol)
            if not page.success:
                raise ValueError('Unsuccessful page')
            rows, meta = ms.to_builtins(page.data), ms.to_builtins(page.meta)
            cursor = meta.get('next_cursor')
            if (len(rows) != meta['count'] or len(rows) > limit or
                    meta['has_more'] is not bool(cursor) or cursor in seen or
                    (cursor and not rows)):
                raise ValueError('Invalid count or cursor')
            for row in rows:
                stamp = millis(row['timestamp'])
                if not previous <= stamp < end:
                    raise ValueError('Out-of-range or unsorted data')
                row['timestamp'] = previous = stamp
            yield rows
            if not cursor:
                return
            seen.add(cursor)
            params['cursor'] = cursor


def millis(text):
    match = STAMP.fullmatch(text)
    if not match:
        raise ValueError('Expected ISO execution time aligned to milliseconds')
    whole, digits, zone = match.groups()
    dt = datetime.fromisoformat(whole + ('+00:00' if zone == 'Z' else zone))
    elapsed = dt - EPOCH
    return (elapsed.days * 86_400 + elapsed.seconds) * 1000 + int((digits or '').ljust(3, '0'))


def utc(t):
    return datetime.fromtimestamp(t / 1000, timezone.utc).isoformat(timespec='milliseconds')


def mapping(diffs, stamps):
    blocks, times = defaultdict(set), defaultdict(set)
    for r in diffs:
        blocks[r['timestamp']].add(r['block_number'])
        times[r['block_number']].add(r['timestamp'])
    matched = sum(len(blocks.get(t, ())) == 1 for t in stamps)
    if not blocks or not stamps:
        raise ValueError('Empty grouping sample')
    return dict(diff_timestamps=len(blocks), blocks=len(times),
                max_blocks_per_ms=max(map(len, blocks.values())),
                share_ms_multiple_blocks=sum(len(b) > 1 for b in blocks.values()) / len(blocks),
                max_ms_per_block=max(map(len, times.values())),
                trade_timestamps=len(stamps), matched_once=matched,
                share_matched_once=matched / len(stamps))


def grouping_proof(client, symbol, start, *, allow_single_leg=False):
    """Choose the busiest and quietest active minutes by leg count in hour one."""
    def hour(limit):
        return [r for p in client.batches(symbol, start, start + HOUR, limit) for r in p]

    small = hour(1_000)
    # The sample is a separate request; check pairs even if the main query is intact.
    for _ in groups_from_pages([small], allow_single_leg=allow_single_leg):
        pass
    counts = Counter(r['timestamp'] // WINDOW * WINDOW for r in small)
    if len(counts) < 2:
        raise ValueError('Need two active minutes in hour one')
    spans = [max(counts, key=counts.get), min(counts, key=lambda t: (counts[t], -t))]
    diffs, stamps, samples = [], set(), []
    for t in spans:
        rows = [r for p in client.batches(symbol, t, t + WINDOW, 1000, diffs=True) for r in p]
        ts = {r['timestamp'] for r in small if t <= r['timestamp'] < t + WINDOW}
        samples.append(dict(start=utc(t), end=utc(t + WINDOW), rows=counts[t],
                            diff_rows=len(rows), **mapping(rows, ts)))
        stamps.update(ts)
        diffs.extend(rows)
    proof = dict(rule='First UTC hour: earliest busiest and latest quietest active minute by leg count',
                 samples=samples, **mapping(diffs, stamps))
    proof['passed'] = (proof['max_blocks_per_ms'] == proof['max_ms_per_block'] == 1
                       and proof['share_matched_once'] == 1)
    if not proof['passed']:
        return proof

    def bag(rows):
        return Counter((r['trade_id'], r['side'], r['crossed'], r['timestamp'],
                        r['price'], r['size']) for r in rows)

    large = hour(50_000)
    proof['cursor'] = dict(start=utc(start), end=utc(start + HOUR), rows_1000=len(small),
                           rows_50000=len(large), multiset_equal=bag(small) == bag(large))
    proof['passed'] = proof['cursor']['multiset_equal']
    proof['rows_per_day_estimate_from_hour_one'] = 24 * len(small)
    return proof


@dataclass(frozen=True, slots=True)
class Group:
    time: int
    values: tuple[Decimal, ...]
    cuts: tuple[int, ...] = ()  # number of trades before each within-group page break

    @property
    def gross(self):
        return sum(map(abs, self.values), ZERO)


def amounts(row):
    try:
        price, size = Decimal(row['price']), Decimal(row['size'])
    except InvalidOperation as err:
        raise ValueError('Invalid trade amount') from err
    if not (price.is_finite() and size.is_finite() and price > 0 and size > 0):
        raise ValueError('Invalid trade price or size')
    return price, size


def groups_from_pages(pages, stats=None, *, allow_single_leg=False):
    """Group across pages. Only a new timestamp or EOF seals the pending group.

    Use the API position of each taker leg (maker position if it is all we have).
    Page cuts use the very same deduplicated trades so a split pair cannot
    turn into two trades in the naive comparison.
    """
    seen = set()
    hashes = {}
    orders = {}
    zero_times, zero_orders = set(), set()
    counters = Counter(rows=0, pages=0, single_leg=0, maker_only=0, split_groups=0,
                       split_boundaries=0, split_trades=0, missing_tx_hash=0, zero_hash_trades=0,
                       groups_on_two_pages=0, groups_on_three_pages=0, groups_on_more_pages=0)

    def stream():
        for page, rows in enumerate(pages):
            counters['pages'] += 1
            for r in rows:
                counters['rows'] += 1
                yield page, r

    for t, items in groupby(stream(), key=lambda item: item[1]['timestamp']):
        pairs = defaultdict(list)
        first = last = None
        for n, (page, row) in enumerate(items):
            if first is None:
                first = page
            last = page
            if row['side'] not in ('B', 'A') or type(row['crossed']) is not bool:
                raise ValueError('Invalid side or taker flag')
            pairs[row['trade_id']].append((n, page, row))
        trades = []
        for trade_id, legs in pairs.items():
            if trade_id in seen or len(legs) > 2:
                raise ValueError('Repeated trade ID or more than two legs')
            seen.add(trade_id)
            price, size = amounts(legs[0][2])
            if len(legs) == 2:
                a, b = (leg[2] for leg in legs)
                if (a['side'] == b['side'] or a['crossed'] == b['crossed'] or
                        (price, size) != amounts(b)):
                    raise ValueError('Inconsistent trade legs')
                counters['split_trades'] += legs[0][1] != legs[1][1]
            else:
                if not allow_single_leg:
                    raise ValueError('Found a single leg; use --allow-single-leg to accept incomplete pairs')
                counters['single_leg'] += 1
            pos, page, r = max(legs, key=lambda leg: leg[2]['crossed'])
            counters['maker_only'] += not r['crossed']
            buy = (r['side'] == 'B') == r['crossed']
            trades.append((pos, page, price * size * (1 if buy else -1)))
            tx = r['tx_hash']
            if not tx:
                counters['missing_tx_hash'] += 1
                continue
            # Retain first time/order plus mismatch flags, not sets per hash.
            order = r['order_id'] if r['crossed'] else None
            if int(tx, 16) == 0:
                zero_times.add(t)
                if order is not None:
                    zero_orders.add(order)
                counters['zero_hash_trades'] += 1
            h = hashes.setdefault(tx, [0, t, False, order, False])
            h[0] += 1
            h[2] |= t != h[1]
            if order is not None:
                if h[3] is None:
                    h[3] = order
                h[4] |= order != h[3]
                if orders.setdefault(order, tx) != tx:
                    orders[order] = None
        trades.sort()
        cuts = tuple(i for i in range(1, len(trades)) if trades[i][1] != trades[i-1][1])
        assert first is not None and last is not None
        counters['groups_on_two_pages'] += last - first == 1
        counters['groups_on_three_pages'] += last - first == 2
        counters['groups_on_more_pages'] += last - first > 2
        counters['split_groups'] += first != last
        counters['split_boundaries'] += last - first
        yield Group(t, tuple(x[2] for x in trades), cuts)

    if not seen:
        raise ValueError('No trades in this window')
    if stats is not None:
        stats.update(counters, trades=len(seen))
        fills = [h[0] for h in hashes.values()]
        stats['tx_hash'] = dict(hashes=len(fills), median_fills=median(fills) if fills else None,
                                max_fills=max(fills, default=0),
                                zero_hash_times=len(zero_times), zero_hash_orders=len(zero_orders),
                                nonzero_multiple_times=sum(h[2] for tx, h in hashes.items() if int(tx, 16)),
                                nonzero_max_fills=max((h[0] for tx, h in hashes.items() if int(tx, 16)), default=0),
                                fills_per_hash=dict(sorted(Counter(fills).items())),
                                multiple_times=sum(h[2] for h in hashes.values()),
                                multiple_taker_orders=sum(h[4] for h in hashes.values()),
                                taker_orders_with_hash=len(orders),
                                orders_with_multiple_hashes=sum(v is None for v in orders.values()))


def windows(groups):
    """Yield each group, prior flow after expiration and complete net in (t-W,t]."""
    recent = deque()
    net = ZERO
    for g in groups:
        if recent and recent[-1][0] >= g.time:
            raise ValueError('Block groups must be strictly ordered')
        while recent and recent[0][0] <= g.time - WINDOW:
            net -= recent.popleft()[1]
        delta = sum(g.values, ZERO)
        recent.append((g.time, delta))
        yield g, net, net + delta
        net += delta


@dataclass(frozen=True, slots=True)
class Trigger:
    time: int
    side: str
    index: int  # 1-based within the group
    net: Decimal
    rearmed_at: int | None = None


def detect(frames, threshold, mode):
    """Start armed at zero. No evaluation on idle time or expiration alone."""
    if mode not in ('fill', 'block', 'page'):
        raise ValueError('Expected fill, page or block')
    high = Decimal(threshold)
    low = high / 2
    armed = True
    rearmed_at = None
    events = []
    for g, base, final in frames:
        if mode == 'block' or len(g.values) == 1 or (mode == 'page' and not g.cuts):
            points = ((len(g.values), final),)
        elif mode == 'page':
            points = [(i, base + sum(g.values[:i], ZERO)) for i in g.cuts]
            points.append((len(g.values), final))
        else:
            points = enumerate(accumulate(g.values, initial=base))
            next(points)  # base is not a fill
        for i, net in points:
            if armed and abs(net) >= high:
                events.append(Trigger(g.time, 'BUY' if net > 0 else 'SELL', i, net, rearmed_at))
                armed = False
            elif not armed and abs(net) < low:
                armed = True
                rearmed_at = g.time
    return events


def compare(frames, threshold):
    if not isinstance(frames, (list, tuple)):
        frames = list(frames)
    fills = detect(frames, threshold, 'fill')
    blocks = detect(frames, threshold, 'block')
    naive = detect(frames, threshold, 'page')
    block_sides = {e.time: e.side for e in blocks}
    fill_sides = defaultdict(set)
    lookup = {g.time: (g, base, net) for g, base, net in frames}
    counts = Counter(confirmed=0, not_confirmed=0, reversed=0, state_diverged=0)
    candidates = []
    positions = {g.time: i for i, (g, _, _) in enumerate(frames)}
    outside = same_block = 0
    for e in fills:
        fill_sides[e.time].add(e.side)
        g, base, final = lookup[e.time]
        if e.time in block_sides:
            label = 'confirmed' if e.side == block_sides[e.time] else 'reversed'
        elif (final if e.side == 'BUY' else -final) < threshold:
            label = 'not_confirmed'
        else:
            # A partial re-arm can cause a new trigger while block mode stays disarmed.
            label = 'state_diverged'
            if e.rearmed_at is None:
                raise AssertionError('Divergence without a per-trade reset')
            same_block += e.rearmed_at == e.time
        counts[label] += 1
        if label in ('not_confirmed', 'reversed'):
            inside = abs(base) < threshold
            outside += not inside
            # Publishing two rolling nets reveals their difference. Do not
            # isolate a single trade in the prefix, remainder or prior window.
            i = positions[g.time]
            single_carry = (i > 0 and frames[i-1][0].time > g.time - WINDOW
                            and len(frames[i-1][0].values) == 1
                            and (i == 1 or frames[i-2][0].time <= g.time - WINDOW))
            if 2 <= e.index <= len(g.values) - 2 and not single_carry:
                candidates.append((inside, g.gross, -e.time, -e.index, e, label))

    def bag(events):
        return Counter((e.time, e.side) for e in events)

    page, full = bag(naive), bag(blocks)
    pagination = dict(naive_triggers=len(naive), extra=(page-full).total(),
                      missed=(full-page).total(),
                      changed_groups=len({t for t, _ in (page-full) + (full-page)}),
                      early=sum(e.index < len(lookup[e.time][0].values) for e in naive))
    unmatched = counts['not_confirmed'] + counts['reversed'] + counts['state_diverged']
    result = dict(threshold=threshold, per_fill=len(fills), block_group=len(blocks), **counts,
                  unmatched_per_fill=unmatched,
                  unmatched_pct=100 * unmatched / len(fills) if fills else None,
                  state_diverged_same_block_rearm=same_block,
                  state_diverged_prior_block_rearm=counts['state_diverged'] - same_block,
                  unconfirmed_or_reversed_outside_band_after_expiry=outside,
                  block_missed=sum(not fill_sides[e.time] for e in blocks),
                  block_different_side=sum(bool(fill_sides[e.time]) and e.side not in fill_sides[e.time]
                                           for e in blocks), pagination=pagination)
    return result, candidates, blocks


def relevant(frames, threshold):
    """Compress only repeated resets, same-side excursions and inert regions.

    Every prefix in any permutation lies between all sells first and all buys
    first. If those bounds straddle a decision boundary, keep the entire group.
    Otherwise the group does nothing, resets, or fires (if armed) and disarms.
    Repeating the latter two operations cannot add events. This shortcut is
    only used to speed up the shuffle experiment, not the baseline replay.
    """
    last = None
    half = Decimal(threshold) / 2
    for i, (g, base, final) in enumerate(frames):
        lo = base + sum((x for x in g.values if x < 0), ZERO)
        hi = lo + g.gross
        if -half < lo and hi < half:
            state = 'reset'
        elif lo >= threshold or hi <= -threshold:
            state = 'disarm'
        elif (-threshold < lo and hi <= -half) or (half <= lo and hi < threshold):
            continue
        else:
            state = None
        if state is None or last != state:
            yield i
        last = state


def shuffle_study(frames, rows, baselines, repeats):
    rng = Random(SEED)
    indices = [list(relevant(frames, r['threshold'])) for r in rows]
    results = [[] for r in rows]
    original = {}
    changed = Counter()
    grouped_changes = Counter()
    for r, selected in zip(rows, indices):
        reduced = [frames[i] for i in selected]
        events = detect(frames, r['threshold'], 'fill')
        original[r['threshold']] = [(e.time, e.side) for e in events]
        if detect(reduced, r['threshold'], 'fill') != events:
            raise AssertionError('Shuffle reduction changed per-trade baseline')
    # All groups are permuted. Only the state-relevant subset needs replay.
    wanted = set().union(*indices)
    multi = [(i, g.values) for i, (g, _, _) in enumerate(frames) if len(g.values) > 1]
    for _ in range(repeats):
        shuffled = {}
        for i, values in multi:
            v = list(values)
            rng.shuffle(v)
            if i in wanted:
                g, base, final = frames[i]
                shuffled[i] = (Group(g.time, tuple(v)), base, base + sum(v, ZERO))
                if shuffled[i][2] != final:
                    raise AssertionError('Permutation changed the block sum')
        for row, selected, expected, counts in zip(rows, indices, baselines, results):
            subset = [shuffled.get(i, frames[i]) for i in selected]
            h = row['threshold']
            grouped = detect(subset, h, 'block')
            grouped_changes[h] += [(e.time, e.side) for e in grouped] != [(e.time, e.side) for e in expected]
            if grouped != expected:
                raise AssertionError('Permutation changed block triggers')
            events = detect(subset, h, 'fill')
            changed[h] += [(e.time, e.side) for e in events] != original[h]
            counts.append(len(events))
    for row, counts in zip(rows, results):
        row['shuffle'] = dict(min=min(counts), median=median(counts), max=max(counts),
                              changed_time_or_side=changed[row['threshold']],
                              grouped_changed_time_or_side=grouped_changes[row['threshold']],
                              block_group=row['block_group'], identical_block_events=True)


def episode(frames, choices):
    """Prefer a genuine within-group crossing over a first evaluation after expiration."""
    if not choices:
        return None
    best = {h: max(events) for h, events in choices.items()}
    threshold = min(best, key=lambda h: (not best[h][0], abs(h - 3_000_000), h))
    inside, _, _, _, e, label = best[threshold]
    g, base, final = next(f for f in frames if f[0].time == e.time)
    info: dict = dict(threshold=threshold, time=utc(e.time), trades=len(g.values),
                net_after_expiry=str(base), starts_inside_band=inside,
                side=e.side, index=e.index, net_at_trigger=str(e.net), net_at_close=str(final),
                classification=label, block_side=None if label == 'not_confirmed' else
                ('SELL' if e.side == 'BUY' else 'BUY'))
    return info


def replay(client, symbol, start, end, thresholds, repeats, limit, *, allow_single_leg=False):
    proof = grouping_proof(client, symbol, start, allow_single_leg=allow_single_leg)
    summary: dict = dict(symbol=symbol, start=utc(start), end_exclusive=utc(end),
                   page_limit=limit, window_ms=WINDOW, shuffles=repeats, seed=SEED,
                   grouping_proof=proof, allow_single_leg=allow_single_leg, projection=PROJECTION,
                   initial_state='Armed with no history; no checks at expiry or idle times. State carries across days within a run.',
                   coverage='Returned rows only. Continuous coverage is not verified. Groups use execution milliseconds; block mapping was sampled only.')
    if not proof['passed']:
        return summary
    pages = client.batches(symbol, start, end, limit)
    frames = list(windows(groups_from_pages(pages, summary, allow_single_leg=allow_single_leg)))
    summary['grouping_proof']['tx_hash'] = summary.pop('tx_hash')
    largest = max((g for g, _, _ in frames), key=lambda g: g.gross)
    summary.update(block_groups=len(frames), first_trade_time=utc(frames[0][0].time),
                   last_trade_time=utc(frames[-1][0].time),
                   mixed_groups=sum(min(g.values) < 0 < max(g.values) for g, _, _ in frames),
                   max_group_notional=str(largest.gross) if len(largest.values) > 1 else None,
                   rows_per_day=summary['rows'] * oxa.DAY_MS / (end - start),
                   split_groups_with_trades_on_both_pages=sum(bool(g.cuts) for g, _, _ in frames))
    rows, choices, baselines = [], {}, []
    for threshold in thresholds:
        result, candidates, baseline = compare(frames, threshold)
        rows.append(result)
        if candidates:
            choices[threshold] = candidates
        baselines.append(baseline)
    summary['definitions'] = DEFINITIONS
    summary['thresholds'] = rows
    summary['example_rule'] = ('Shortfall or opposite signal; at least two trades through the trigger and at least two after it, '
                               'no singleton carry. Prefer starts inside band after expiry, '
                               'then threshold closest to $3M (lower first), highest gross, earliest time and trade')
    summary['example'] = episode(frames, choices)
    shuffle_study(frames, rows, baselines, repeats)
    return summary
