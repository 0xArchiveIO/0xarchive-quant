"""Fetch a window, select executions, replay them. The replay needs a supported NautilusTrader."""
import json
import re
import subprocess
import tempfile
from collections import defaultdict
from copy import deepcopy
from decimal import ROUND_HALF_UP, Decimal
from statistics import median

import late_fill as lf
from book import GapError, ordered_blocks, utc
from match import scan

CONTROL_VERSION = '1.231.0'


def fetch(client, symbol, start, end):
    """L4 snapshot at start; trades and L4 diffs in [start + 1 ms, end); L4 snapshot at end.

    Events at exactly `end` are fetched separately and only used to line the rebuilt
    book up with the end snapshot.
    """
    lf.require_btc(symbol)
    bn, book = client.snapshot(symbol, start)
    trades = list(client.rows(f'trades/{symbol}', start + 1, end))
    diffs = list(client.rows(f'orderbook/{symbol}/l4/diffs', start + 1, end))
    if diffs and diffs[0]['block_number'] <= bn:
        raise GapError('First diff block does not follow the starting snapshot block')
    end_bn, end_book = client.snapshot(symbol, end)
    tail = list(client.rows(f'orderbook/{symbol}/l4/diffs', end, end + 1))
    window = dict(symbol=symbol, snapshot_at=utc(start), events_from=utc(start + 1),
                  events_to_exclusive=utc(end), end_snapshot_at=utc(end))
    return dict(snapshot_block=bn, book=book, trades=trades, diffs=diffs, end_snapshot_block=end_bn,
                end_book=end_book, tail=tail, window=window)


def select(data):
    """Scan the hour on a copy of the book. Returns counts, eligible list, block times, final book."""
    book = deepcopy(data['book'])
    counts, eligible, times, _ = scan(book, data['trades'], data['diffs'])
    counts['e'] = sum(e['late_excess'] > 0 for e in eligible)
    return counts, eligible, times, book


def reconcile_end(data, book):
    """Line the rebuilt book up with the end snapshot and compare every price level.

    Returns (summary, unequal levels). Diffs at exactly the end millisecond are applied
    first when the snapshot's block covers them.
    """
    end_bn = data['end_snapshot_block']
    last = data['diffs'][-1]['block_number'] if data['diffs'] else None
    if last is not None and last > end_bn:
        raise GapError('Replayed diffs run past the end snapshot block')
    covered = [e for e in data['tail'] if e['block_number'] <= end_bn]
    for _, events in ordered_blocks(covered):
        if last is not None and events[0]['block_number'] <= last:
            raise GapError('End-millisecond diffs overlap the replayed hour')
        for e in events:
            book.apply(e)
    summary, unequal = lf.reconcile(book, data['end_book'])
    summary.update(end_snapshot_block=end_bn, last_replayed_block=last,
                   end_millisecond_events_applied=len(covered),
                   end_millisecond_events_beyond_snapshot=len(data['tail']) - len(covered))
    return summary, unequal


def require_clean_at(unequal, pick):
    """Fail loudly if the rebuilt and snapshot books differ at the selected price."""
    bad = {lvl: v for lvl, v in unequal.items() if lvl == (pick['maker'], pick['price'])}
    if bad:
        raise GapError(f'Rebuilt book differs from the end snapshot at the selected price: {bad}')


def levels_before(data, picks):
    """Top levels (plus each target) just before each pick's block, from one pass over the diffs.

    Returns ({(block, side, price): level rows}, set of keys whose target sat outside the base depth).
    Only the small level lists are kept, not whole books.
    """
    wanted = defaultdict(set)
    for p in picks:
        wanted[p['block']].add((p['maker'], p['price']))
    order, out, extra = sorted(wanted), {}, set()
    book = deepcopy(data['book'])
    for b, events in ordered_blocks(data['diffs']):
        while order and order[0] <= b:
            blk = order.pop(0)
            for level in wanted[blk]:
                out[blk, level[0], level[1]] = lf.case_levels(book, level)
                if lf.outside_base(book, level):
                    extra.add((blk, level[0], level[1]))
        if not order:
            break
        for e in events:
            book.apply(e)
    return out, extra


def case_for(pick, books):
    levels = lf.check_levels(books[pick['block'], pick['maker'], pick['price']], pick)
    return lf.to_case(pick, levels, None) | dict(before=str(pick['before']))


def positive_case(case):
    """Same execution, our order placed with nothing displayed ahead of it: it should fill."""
    return dict(case, front=True)


def delays_ns(times):
    """Replay delays (ns) from the median positive gap between successive blocks, or None without gaps."""
    gaps, stats = lf.block_gaps(times)
    if not gaps:
        return None, stats
    exact = Decimal(str(median(gaps)))
    ms = int(exact.to_integral_value(rounding=ROUND_HALF_UP))
    stats.update(median_ms=str(exact), replay_delay_ms=ms, min_ms=min(gaps), max_ms=max(gaps))
    return {'1ms': 1_000_000, 'block': ms * 1_000_000}, stats


def fills(results):
    return {k: v['filled'] for k, v in results.items()}


def classify(filled, submitted):
    filled, submitted = Decimal(filled), Decimal(submitted)
    return 'zero' if filled == 0 else 'full' if filled == submitted else 'partial'


def positive_summary(results, submitted):
    """Every ordering should fill the whole order for a placement with nothing ahead."""
    kinds = {k: classify(v, submitted) for k, v in fills(results).items()}
    return dict(submitted=str(submitted), filled=fills(results), kinds=kinds,
                all_full=all(kind == 'full' for kind in kinds.values()))


def sweep(picks, books, delay_ns):
    """Replay each pick's own order with the book update first and with the trade first."""
    import replay
    cases = []
    for e in picks:
        case = case_for(e, books)
        late = Decimal(replay.simulate(case, 'late', delay_ns)['filled'])
        normal = Decimal(replay.simulate(case, 'normal', delay_ns)['filled'])
        cases.append(dict(block=e['block'], submitted=case['order'], filled_late=str(late), filled_normal=str(normal)))
    sub = [Decimal(c['submitted']) for c in cases]
    late = [Decimal(c['filled_late']) for c in cases]
    normal = [Decimal(c['filled_normal']) for c in cases]
    summary = dict(replayed=len(cases),
                   full_fills=sum(f == s for f, s in zip(late, sub)),
                   partial_fills=sum(0 < f < s for f, s in zip(late, sub)),
                   zero_fills=sum(f == 0 for f in late),
                   total_filled_btc=str(sum(late, Decimal(0))), total_submitted_btc=str(sum(sub, Decimal(0))),
                   max_filled_btc=str(max(late, default=Decimal(0))),
                   book_update_first_orders_filled=sum(f > 0 for f in late),
                   trade_first_orders_filled=sum(f > 0 for f in normal))
    return summary, cases


def control(case, delays, positive, python, folder):
    """Run control_run.py in another interpreter. Returns a dict with a status of completed or failed."""
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for name, obj in (('case', case), ('delays', delays), ('positive', positive)):
            paths.append(f'{tmp}/{name}.json')
            json.dump(obj, open(paths[-1], 'w'))
        out = subprocess.run([python, f'{folder}/control_run.py', *paths, CONTROL_VERSION],
                             capture_output=True, text=True, cwd=folder, env={'HOME': tmp, 'PATH': '/usr/bin:/bin'})
    if out.returncode:
        return dict(status='failed', error=re.sub(r'/\S+', '<path>', out.stderr[-300:]).strip())
    result = json.loads(out.stdout.strip().splitlines()[-1])
    if result['version'] != CONTROL_VERSION:
        return dict(status='failed', error=f"control reported {result['version']}")
    return dict(result, status='completed')
