"""Score queue-position estimators against the queue rebuilt from Hyperliquid L4 data.

    python benchmark.py                     # SOL, 10 minutes, about 50 credits
    python benchmark.py --published         # the 18 windows in the README, about 1,700 credits
"""
import argparse
import json
from array import array
from collections import Counter, defaultdict
from pathlib import Path

import oxa
from estimators import JUMP_MS, RecentAdds, build
from replay import Book, GapError, event_key, level_of, millis, utc
from window import MINUTE_MS, load

HERE = Path(__file__).resolve().parent
TOP_PRICES = 5
TINY = 1e-6  # below the smallest order size step, above float rounding
PUBLISHED = [(symbol, start) for symbol in ('BTC', 'ETH', 'SOL') for start in (
    '2026-12-10T03:00:00Z', '2026-12-12T17:00:00Z', '2026-12-15T14:00:00Z',
    '2026-12-17T22:00:00Z', '2026-12-20T08:00:00Z', '2026-12-21T06:00:00Z')]


class Tracked:
    """One real order, followed from the close of the block it joined in until its first fill, change or cancel."""
    def __init__(self, joined, ahead, own, fit):
        self.joined, self.own, self.ahead = joined, own, ahead
        self.recent = {'order': RecentAdds(), 'block': RecentAdds()}
        self.views = {view: build(ahead, own, fit[view], view == 'order') if fit else {} for view in self.recent}


def ahead_of_each(queue):
    result, running = {}, 0.0
    for oid, size in queue.items():
        result[oid] = running
        running += float(size)
    return result, running


def replay(window, joined_from, joined_to, fit=None, on_close=None, on_exit=None):
    """Replay the window. Without `fit`, tally the constants. With it, collect every estimator's error."""
    book, tracked, closing = window['opening'].copy(), defaultdict(dict), {}
    tally, adds, errors, orders = Counter(), Counter(), defaultdict(lambda: array('f')), set()
    last_stamp = joined_from

    def change(level, before, after, oid, left, traded, joined, stamp, placed):
        """Show one order-level change to every tracked order at the level."""
        place = {o: i for i, o in enumerate(before)}
        place_after = {o: i for i, o in enumerate(after)} if joined else {}
        total = float(sum(before.values()))
        for target, order in tracked[level].items():
            now, recent = total, order.recent['order']
            canceled = left - traded
            if traded > TINY:
                now -= traded
                for e in order.views['order'].values():
                    e.trade(traded, now)
            if canceled > TINY:
                was_ahead, is_match = place[oid] < place[target], recent.take(canceled)
                tally['order', 'cancel', is_match] += canceled
                tally['order', 'cancel_ahead', is_match] += canceled * was_ahead
                for e in order.views['order'].values():
                    e.cancel(canceled, now, now - canceled, is_match, was_ahead)
                now -= canceled
            if joined > TINY:
                was_ahead, age = place_after[oid] < place_after[target], stamp - order.joined
                now += joined
                recent.add(joined)
                young = age < JUMP_MS
                adds['under_400ms' if young else 'later', 'ahead' if was_ahead else 'behind'] += 1
                adds['ahead_without_insert_before'] += was_ahead and not placed
                if young:
                    tally['order', 'add'] += joined
                    tally['order', 'add_ahead'] += joined * was_ahead
                for e in order.views['order'].values():
                    e.add(joined, now, age, was_ahead)

    def close(level, traded, stamp):
        """Show the block's net change to every tracked order at the level, then score both views."""
        ahead, total = ahead_of_each(book.levels.get(level, {}))
        net = total - closing[level] + traded
        for target, order in tracked[level].items():
            views, recent, age = order.views['block'].values(), order.recent['block'], stamp - order.joined
            after_trades = closing[level] - traded
            adds['block_views'] += 1
            adds['block_views_trades_exceed_others'] += traded > closing[level] - order.own + TINY
            expected = max(0.0, order.ahead - traded)
            if traded > TINY:
                for e in views:
                    e.trade(traded, after_trades)
            if net > TINY:
                recent.add(net)
                if age < JUMP_MS:
                    tally['block', 'add'] += net
                    tally['block', 'add_ahead'] += ahead[target] - expected
                for e in views:
                    e.add(net, total, age)
            elif net < -TINY:
                is_match = recent.take(-net)
                tally['block', 'cancel', is_match] -= net
                tally['block', 'cancel_ahead', is_match] += expected - ahead[target]
                for e in views:
                    e.cancel(-net, after_trades, total, is_match)
            order.ahead = ahead[target]
            others = total - order.own
            if fit and others > TINY:
                orders.add(target)
                for view, estimators in order.views.items():
                    for name, e in estimators.items():
                        e.clamp(total)
                        errors[view, name].append(abs(e.ahead - order.ahead) / others)
                if on_close is not None:
                    on_close(target, stamp, book, level, order, others, age)
        closing[level] = total

    for _, stamp, rows in window['blocks']:
        last_stamp = stamp
        fresh, traded_at, touched = [], Counter(), set()
        for row in rows:
            oid, level, kind = row['oid'], level_of(row), row['diff_type']
            resting, seen = book.locations.get(oid), book.seen(oid)
            before = {at: dict(book.levels.get(at, {})) for at in {level, resting} if tracked.get(at)}
            old, new = (float(size) for size in book.apply(row))
            if kind != 'new' and old == new:
                continue  # a repeat notice for a removed order, or an update that changes nothing
            for at, queue in before.items():
                popped = tracked[at].pop(oid, None)
                left = joined = 0.0
                if at == resting:
                    left = old if kind == 'new' else max(0.0, old - new)
                    joined = max(0.0, new - old) if kind != 'new' else 0.0
                if at == level and kind == 'new':
                    joined = new
                traded = min(left, float(window['fills'].get(event_key(row), 0)))
                if popped is not None and on_exit is not None:
                    on_exit(oid, stamp, 'fill' if traded > TINY else 'cancel')
                traded_at[at] += traded
                touched.add(at)
                change(at, queue, book.levels.get(at, {}), oid, left, traded, joined, stamp, row.get('insert_before') is not None)
            if kind == 'new' and not seen and joined_from <= stamp < joined_to:
                fresh.append(oid)
        for level in touched:
            close(level, traded_at[level], stamp)
        best = {side: sorted((p for s, p in book.levels if s == side), reverse=side == 'B')[:TOP_PRICES]
                for side in 'AB'} if fresh else {}
        for oid in fresh:
            level = book.locations.get(oid)
            if level and level[1] in best[level[0]]:
                ahead, closing[level] = ahead_of_each(book.levels[level])
                tracked[level][oid] = Tracked(stamp, ahead[oid], float(book.levels[level][oid]), fit)
    if on_exit is not None:
        for level_orders in tracked.values():
            for oid in level_orders:
                on_exit(oid, last_stamp, 'open')
    return tally, adds, errors, len(orders)


def constants(tally):
    """The shares each view would have needed in the first half of the window."""
    def share(top, bottom):
        if bottom <= TINY:
            raise GapError('The first half of the window has too little activity to fit; try a longer window')
        return min(1.0, max(0.0, top / bottom))
    return {view: {'matched': share(tally[view, 'cancel_ahead', True], tally[view, 'cancel', True]),
                   'unmatched': share(tally[view, 'cancel_ahead', False], tally[view, 'cancel', False]),
                   'jump': share(tally[view, 'add_ahead'], tally[view, 'add'])} for view in ('order', 'block')}


def describe(values):
    ranked = sorted(values)
    at = lambda q: ranked[min(len(ranked) - 1, int(q * len(ranked)))]
    return {'mean': sum(ranked) / len(ranked), 'median': at(.5), 'p90': at(.9), 'p99': at(.99), 'max': ranked[-1]}


def score(client, symbol, start, minutes):
    """Fit on orders that joined in the first half of the window, score orders that joined in the second."""
    begin = millis(start)
    middle, end = begin + minutes * MINUTE_MS // 2, begin + minutes * MINUTE_MS
    window = load(client, symbol, begin, minutes)
    fitting = dict(window, blocks=[b for b in window['blocks'] if b[1] < middle])
    fit = constants(replay(fitting, begin, middle)[0])
    _, adds, errors, orders = replay(window, middle, end + 1, fit)
    if not errors:
        raise GapError(f'{symbol} {start}: no order to score; try a longer window')
    return {'symbol': symbol, 'start': utc(begin), 'minutes': minutes, 'diffs': window['diffs'],
            'snapshots_matched': window['snapshots'], 'levels_matched': window['levels_checked'],
            'maker_fill_match_rate': window['maker_fill_match_rate'], 'orders': orders,
            'observations': len(errors['block', 'power_2']), 'fit': fit,
            'adds': {**{f'{when}_{where}': adds[when, where] for when in ('under_400ms', 'later') for where in ('ahead', 'behind')},
                     **{k: adds[k] for k in ('ahead_without_insert_before', 'block_views', 'block_views_trades_exceed_others')}},
            'error': {view: {name: describe(v) for (seen, name), v in errors.items() if seen == view} for view in ('order', 'block')}}


def summarize(windows):
    """Average each statistic over windows, so busy windows do not outweigh quiet ones."""
    names = {view: list(windows[0]['error'][view]) for view in ('order', 'block')}
    return {'windows': len(windows), 'orders': sum(w['orders'] for w in windows),
            'observations': sum(w['observations'] for w in windows),
            'levels_matched': sum(w['levels_matched'] for w in windows),
            'snapshots_matched': sum(w['snapshots_matched'] for w in windows),
            'adds': {k: sum(w['adds'][k] for w in windows) for k in windows[0]['adds']},
            'error': {view: {name: {stat: sum(w['error'][view][name][stat] for w in windows) / len(windows)
                                    for stat in ('mean', 'median', 'p90', 'p99')} | {'max': max(w['error'][view][name]['max'] for w in windows)} for name in names[view]} for view in names},
            'windows_beating_power_2_on_mean': {view: {name: sum(w['error'][view][name]['mean'] < w['error'][view]['power_2']['mean']
                                                                 for w in windows) for name in names[view]} for view in names}}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--symbol', help='default: SOL')
    parser.add_argument('--start', help='timestamp with UTC offset; default: 2026-12-22T12:00:00Z')
    parser.add_argument('--minutes', type=int, help='even number, 4 to 20; default: 10')
    parser.add_argument('--published', action='store_true', help='run the 18 windows in the README')
    parser.add_argument('--cache-dir', type=Path, default=HERE / 'data/cache')
    parser.add_argument('--out', type=Path, help='default: output, or data/run without --published')
    args = parser.parse_args()
    if args.published and any(given is not None for given in (args.symbol, args.start, args.minutes)):
        parser.error('--published runs fixed windows; drop --symbol, --start and --minutes')
    args.symbol = 'SOL' if args.symbol is None else args.symbol
    args.start = '2026-12-22T12:00:00Z' if args.start is None else args.start
    args.minutes = 10 if args.minutes is None else args.minutes
    if args.minutes not in range(4, 21, 2):
        parser.error('--minutes must be an even number from 4 to 20')
    try:
        millis(args.start)
    except ValueError as exc:
        parser.error(str(exc))
    out = args.out or HERE / ('output' if args.published else 'data/run')
    client, windows = oxa.Client(args.cache_dir), []
    try:
        for symbol, start in PUBLISHED if args.published else [(args.symbol, args.start)]:
            windows.append(score(client, symbol, start, 10 if args.published else args.minutes))
            w = windows[-1]
            print(f"{symbol} {w['start']}  {w['orders']:,} orders  {w['levels_matched']:,} levels matched  {w['maker_fill_match_rate']:.1%} of maker fills matched", flush=True)
    except GapError as exc:
        parser.exit(1, f'GapError: {exc}\n')
    total = summarize(windows)
    total['usage'] = {'empty_cache_api_requests': client.requests, 'empty_cache_estimated_credits': client.credits}
    out.mkdir(parents=True, exist_ok=True)
    (out / 'summary.json').write_text(json.dumps({'total': total, 'windows': windows}, indent=1, allow_nan=False) + '\n')
    from chart import draw
    draw(total, windows, out)
    for view, title in (('block', 'book totals once per block'), ('order', 'every order change')):
        print(f'\nAverage error, {title}')
        for name, stats in total['error'][view].items():
            print(f"  {name:24s} mean {stats['mean']:6.1%}   median {stats['median']:6.1%}   p90 {stats['p90']:6.1%}")
    print('\n' + client.receipt())


if __name__ == '__main__':
    main()
