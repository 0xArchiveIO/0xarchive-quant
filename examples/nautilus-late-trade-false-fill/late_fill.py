"""Find one real Hyperliquid execution and replay it through NautilusTrader.

Selection and level maths live in match.py / book.py (no Nautilus needed);
the simulator runs live in replay.py. This module ties them together and
builds the numbers that go into summary.json.
"""
import re
from collections import Counter
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from book import GapError, ZERO, dec, millis, ordered_blocks
from match import DEPTH, RULE, scan, top

SYMBOL = 'BTC'
SCAN_MS = 3_600_000        # one hour
EXTRA_RULE = ('Selected: among executions passing every condition and whose post-block level is below '
              'the trade size (the false-fill-capable set), the largest excess (trade size minus '
              'post-block level), ties by (block, event_index, trade_id).')
BUY, SELL = 'B', 'A'


def default_window(now=None):
    """One hour starting 12:00 UTC yesterday. `now` must be timezone-aware."""
    now = datetime.now(timezone.utc) if now is None else now
    if now.tzinfo is None:
        raise ValueError('now must be timezone-aware')
    today = now.astimezone(timezone.utc).date()
    return day_window((today - timedelta(days=1)).isoformat())


def day_window(day):
    """12:00 to 13:00 UTC on `day`, a YYYY-MM-DD date and nothing else, as epoch milliseconds."""
    if not isinstance(day, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
        raise ValueError(f'DAY must look like 2026-12-20, not {day!r}')
    when = date.fromisoformat(day)
    start = int(datetime(when.year, when.month, when.day, 12, tzinfo=timezone.utc).timestamp() * 1000)
    return start, start + SCAN_MS


def require_btc(symbol):
    """The replay uses BTC price (1 decimal) and size (5 decimal) formatting only."""
    if symbol != SYMBOL:
        raise ValueError(f'This example is BTC only, not {symbol!r}')


def case_levels(book, level):
    """Top DEPTH aggregated levels per side, always including the target level."""
    rows = list(top(book))
    have = {(s, p) for s, p, _ in rows}
    if level not in have:
        rows.append((level[0], level[1], sum(book.levels[level].values(), ZERO)))
    return rows


def outside_base(book, level):
    """True when the target level is not among the DEPTH best levels of its side."""
    return level not in {(s, p) for s, p, _ in top(book)}


def check_levels(levels, pick):
    """The simulated book holds the target level exactly once, at the size the pick saw."""
    hits = [q for s, p, q in levels if (s, p) == (pick['maker'], pick['price'])]
    if len(hits) != 1 or hits[0] != pick['before']:
        raise GapError(f"target level missing, repeated or resized for block {pick['block']}")
    return levels


def block_gaps(times):
    """Positive time differences (ms) between successive blocks in the diff stream, plus counts.

    Backwards block times raise. Equal-time pairs are counted, not used.
    `missing_block_numbers` counts block numbers absent between successive blocks
    that have diffs; they may simply carry no BTC events.
    """
    blocks = sorted(times)
    gaps, equal, missing = [], 0, 0
    for a, b in zip(blocks, blocks[1:]):
        step = times[b] - times[a]
        if step < 0:
            raise GapError(f'block {b} is earlier than block {a}')
        equal += step == 0
        if step:
            gaps.append(step)
        missing += b - a - 1
    return gaps, dict(positive_gaps=len(gaps), equal_time_pairs=equal, missing_block_numbers=missing)


def to_case(pick, levels, trade):
    """Everything replay.simulate needs, as plain strings."""
    return dict(symbol=pick['symbol'], maker=pick['maker'], taker=pick['taker'],
                price=str(pick['price']), size=str(pick['size']), after=str(pick['after']),
                order=str(pick['order']), trade_id=str(pick['trade_id']), time_ms=pick['time_ms'],
                levels=[(s, str(p), str(q)) for s, p, q in levels])


def choose(eligible):
    """Largest excess among the false-fill-capable executions; ties by (block, event_index, trade_id)."""
    capable = [e for e in eligible if e['late_excess'] > 0]
    return min(capable, key=lambda e: (-e['late_excess'], e['block'], e['event_index'], e['trade_id']),
               default=None)


def choose_negative(eligible):
    """First execution with no positive excess; prefer one that leaves more than the trade size."""
    flat = [e for e in eligible if e['late_excess'] == 0]
    return next((e for e in flat if e['after'] > e['size']), flat[0] if flat else None)


NATIVE_DEPTH = 20


def native_check(book, diffs, native, side, price, centre_ms, lo=None, hi=None, depth=NATIVE_DEPTH):
    """Compare the L4-rebuilt level with native L2 snapshots in [centre - 3 s, centre + 3 s) clipped to [lo, hi).

    A snapshot at T is compared with the L4 level after every block whose time is
    < T. A snapshot sharing a millisecond with a block is an unresolved tie and is
    excluded, like a price beyond the snapshot's depth. A price missing from a
    snapshot that shows fewer than `depth` levels, or that lies between the touch
    and the last shown level, is empty. Returns one dict per snapshot.
    """
    book = deepcopy(book)
    lo = centre_ms - 3000 if lo is None else max(lo, centre_ms - 3000)
    hi = centre_ms + 3000 if hi is None else min(hi, centre_ms + 3000)
    snaps = sorted(((millis(s['timestamp']), s) for s in native if lo <= millis(s['timestamp']) < hi),
                   key=lambda item: item[0])
    block_times = {millis(events[0]['timestamp']) for _, events in ordered_blocks(diffs)}
    out, i = [], 0
    level = lambda: sum(book.levels.get((side, price), {}).values(), ZERO)
    for _, events in ordered_blocks(diffs):
        ts = millis(events[0]['timestamp'])
        while i < len(snaps) and snaps[i][0] < ts:
            out.append(_compare(snaps[i], side, price, level(), depth, block_times))
            i += 1
        for e in events:
            book.apply(e)
        if i >= len(snaps):
            break
    while i < len(snaps):
        out.append(_compare(snaps[i], side, price, level(), depth, block_times))
        i += 1
    return out


def _compare(snap, side, price, l4_size, depth, block_times):
    ts, row = snap
    shown = row['bids'] if side == BUY else row['asks']
    if len(shown) > depth:
        raise GapError(f'L2 snapshot shows {len(shown)} levels, more than the {depth} expected')
    native = next((dec(l['sz']) for l in shown if dec(l['px']) == price), None)
    prices = [dec(l['px']) for l in shown]
    worst = (min if side == BUY else max)(prices, default=None)
    inside = len(shown) < depth or (price >= worst if side == BUY else price <= worst)
    if ts in block_times:
        kind = 'unresolved_tie'
    elif native is not None:
        kind = 'visible'
    elif inside:
        kind = 'absent_within_depth'
    else:
        kind = 'outside_depth'
    comparable = kind in ('visible', 'absent_within_depth')
    return dict(time_ms=ts, kind=kind, levels_shown=len(shown), source=row.get('source'),
                native=None if native is None else str(native), l4=str(l4_size),
                equal=comparable and (native or ZERO) == l4_size)


def native_summary(checks):
    """Counts by category; agreement only among comparable snapshots."""
    kinds = Counter(c['kind'] for c in checks)
    comparable = [c for c in checks if c['kind'] in ('visible', 'absent_within_depth')]
    return dict(snapshots=len(checks), visible=kinds['visible'],
                absent_within_depth=kinds['absent_within_depth'], outside_depth=kinds['outside_depth'],
                unresolved_ties=kinds['unresolved_tie'], comparable=len(comparable),
                agree=sum(c['equal'] for c in comparable),
                sources=sorted({str(c['source']) for c in checks}),
                max_levels_shown=max((c['levels_shown'] for c in checks), default=0))


def reconcile(rebuilt, snapshot):
    """Compare aggregate level sizes of two books, every price level present in either."""
    def sizes(book):
        return {level: sum(orders.values(), ZERO) for level, orders in book.levels.items()}
    a, b = sizes(rebuilt), sizes(snapshot)
    unequal = {lvl: a.get(lvl, ZERO) - b.get(lvl, ZERO) for lvl in a.keys() | b.keys()
               if a.get(lvl, ZERO) != b.get(lvl, ZERO)}
    return dict(levels_compared=len(a.keys() | b.keys()),
                levels_equal=len(a.keys() | b.keys()) - len(unequal), levels_unequal=len(unequal),
                max_abs_diff=str(max((abs(v) for v in unequal.values()), default=ZERO))), unequal


# Upstream issue status and commit identifiers observed on 2026-12-21 at 16:05 UTC.
UPSTREAM = dict(
    checked_utc='2026-12-21T16:05Z', issue='nautechsystems/nautilus_trader#6000', issue_state='open',
    issue_comments=0, develop_head='dc602b201aa918d4bebde868d9fd99614d077b2b',
    develop_last_matching_engine_commit='fa8fb1958 (2026-12-21T04:37Z)',
    master_head='94490f6e9c61db83253c19a082f45c4ab1079772 (tag v2.0.0rc11)',
    master_last_matching_engine_commit='81b338a1e (2026-12-10T00:44Z)',
    stable_1_231_0='27a8e54e7ac3c57d6cbf8891f0283dfbaee97317')
