"""One trade, one resting order reduction, one unambiguous change at its level."""
from collections import Counter, defaultdict
from decimal import ROUND_CEILING, Decimal
from statistics import median

from book import (Book, GapError, ZERO, compare, dec, event_key, level_of,
                  match_makers, millis, ordered_blocks, utc)

RULE = ('Candidates, by (block, maker event_index, trade_id): two opposite legs, one taker, '
        'identical time, block, price and size; one exact maker oid reduction in that '
        'block; no other effective event or maker fill at that level; pre-block depth '
        'strictly greater than trade size. Our post-only order joins behind all displayed size. '
        'Order size: smallest lot multiple >= the excess (trade size minus post-block level), '
        'capped by half the post-block level rounded down to a lot, minimum one lot.')
DEPTH = 10


def pairs(trades):
    groups = defaultdict(list)
    for leg in trades:
        if (leg['side'] not in ('B', 'A') or type(leg['crossed']) is not bool
                or dec(leg['size']) <= 0 or dec(leg['price']) <= 0
                or millis(leg['timestamp']) != millis(leg['block_time'])):
            raise GapError('Invalid leg or block time')
        groups[leg['trade_id']].append(leg)
    paired = []
    for legs in groups.values():
        if len(legs) == 1:
            continue
        if len(legs) != 2 or {r['crossed'] for r in legs} != {False, True}:
            raise GapError('Not a maker/taker pair')
        maker, taker = sorted(legs, key=lambda r: r['crossed'])
        if maker['side'] == taker['side'] or any(maker[k] != taker[k]
                for k in ('price', 'size', 'timestamp', 'bn')):
            raise GapError('Legs disagree')
        paired.append((maker, taker))
    return sorted(paired, key=lambda p: (p[0]['bn'], p[0]['event_index'], p[0]['trade_id']))


def depth(book, level):
    return sum(book.levels.get(level, {}).values(), ZERO)


def top(book):
    return [(side, p, depth(book, (side, p))) for side in ('B', 'A')
            for p in sorted((p for s, p in book.levels if s == side), reverse=side == 'B')[:DEPTH]]


def scan(book, trades, diffs):
    paired = pairs(trades)
    counts = dict(legs=len(trades), candidates=len({r['trade_id'] for r in trades}),
                  single_legs=len(trades) - 2 * len(paired), a=len(paired), b=0, c=0, d=0)
    makers = Counter((r['bn'], level_of(r)) for r in trades if not r['crossed'])
    touches, reductions, times = defaultdict(list), defaultdict(list), {}
    for block, events in ordered_blocks(diffs):
        ts = millis(events[0]['timestamp'])
        times[block] = ts
        for e in events:
            if millis(e['timestamp']) != ts or e['side'] not in ('B', 'A'):
                raise GapError('Inconsistent block or side')
            oid, level = e['oid'], level_of(e)
            old = book.locations.get(oid)
            new = e['diff_type'] == 'new'
            # Reprices also touch the old level. Updates follow the resting oid.
            if old is not None and new and old != level:
                touches[block, old].append(e)
            actual = level if new or old is None else old
            key = block, actual
            before = depth(book, actual) if key in makers else ZERO
            prev, now = book.apply(e)
            if old is None and not new:  # echo, already removed
                continue
            touches[key].append(e)
            if not new and prev > now and actual == level and key in makers:
                reductions[block, oid, level].append((e, prev - now, before, depth(book, actual)))
    matched, _ = match_makers(trades, [(e, q) for group in reductions.values()
                                       for e, q, _, _ in group])
    eligible = []
    for maker, taker in paired:
        bn, oid, level = maker['bn'], maker['order_id'], level_of(maker)
        q, ts = dec(maker['size']), millis(maker['timestamp'])
        changes = reductions[bn, oid, level]
        if len(changes) != 1 or times.get(bn) != ts:
            continue
        event, reduction, before, after = changes[0]
        if reduction != q or matched.get(event_key(event)) != q:
            continue
        counts['b'] += 1
        if len(touches[bn, level]) != 1 or makers[bn, level] != 1 or before - after != q:
            continue
        counts['c'] += 1
        if before <= q:
            continue
        counts['d'] += 1
        lot = Decimal('0.00001') if maker['coin'] == 'BTC' else Decimal('0.0001')
        excess = max(ZERO, q - after)
        # Smallest lot multiple >= the excess, capped by half the post-block level
        # rounded down to a lot, minimum one lot.
        need = (excess / lot).to_integral_value(rounding=ROUND_CEILING) * lot
        order = max(lot, min(need, (after // (2 * lot)) * lot))
        eligible.append(dict(symbol=maker['coin'], block=bn, time_ms=ts, time_utc=utc(ts),
                             trade_id=maker['trade_id'], maker=maker['side'], taker=taker['side'],
                             price=level[1], size=q, seq=event['seq'], action=event['diff_type'],
                             before=before, after=after, queue_ahead=before,
                             order=order,
                             event_index=maker['event_index'], late_excess=excess))
    return counts, eligible, times, touches
