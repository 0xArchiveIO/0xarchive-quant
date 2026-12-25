"""Score four first-fill rules on real Hyperliquid L4 resting orders.

    python fill_rules.py               # one SOL window, about 50 credits
    python fill_rules.py --published   # 18 fixed windows, about 1,700 credits
"""
import argparse
import json
import re
from bisect import bisect_left, bisect_right, insort
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory

import oxa
from replay import GapError, dec, event_key, level_of, millis, utc
from window import load

HERE = Path(__file__).resolve().parent
DEFAULT_START = '2026-12-22T12:00:00Z'
PUBLISHED = [(symbol, start) for symbol in ('BTC', 'ETH', 'SOL') for start in (
    '2026-12-10T03:00:00Z', '2026-12-12T17:00:00Z', '2026-12-15T14:00:00Z',
    '2026-12-17T22:00:00Z', '2026-12-20T08:00:00Z', '2026-12-21T06:00:00Z')]
RULES = ('touch', 'trade_through', 'queue_trades_only', 'queue_power2')
GROUPS = ('best_price', 'prices_2_to_5', 'best_5_prices')
AGES = ('under_1s', '1_to_10s', 'over_10s')
LAGS = (0, 1_000, 10_000, 60_000)  # 0 is the block of the real fill
EPS = 1e-5  # fraction of one integer lot, for the power-2 calculation only


def lots(size):
    return int(size * 100_000)  # load() checks the 5-decimal grid


def past(side, price, extreme):
    return extreme is not None and (extreme < price if side == 'B' else extreme > price)


@dataclass(slots=True)
class Order:
    level: tuple
    rank: int
    joined: int
    size: int
    trades_ahead: int
    power_ahead: float
    hits: dict = field(default_factory=dict)
    ahead_insert: bool = False
    power_removed_ahead: bool = False
    filled_at: int | None = None
    through_lag: int | None = None  # ms from the real fill to the first trade beyond the price

    def observe(self, block, stamp, traded, through):
        """Ask about any positive execution, not a complete fill."""
        for i, (name, hit) in enumerate(zip(RULES, (
            traded > 0 or through, through, traded > self.trades_ahead or through,
            traded > self.power_ahead + EPS or through,
        ))):
            if hit and name not in self.hits:
                ahead = (self.trades_ahead, self.power_ahead)[i == 3] if i >= 2 else 0
                self.hits[name] = (block, stamp, traded - ahead < self.size,
                                   self.ahead_insert, self.power_removed_ahead)
        self.trades_ahead = max(0, self.trades_ahead - traded)
        self.power_ahead = max(0.0, self.power_ahead - traded)

    def close(self, traded, opened, closed):
        """Cap both estimates at the other orders still shown; power-2 first splits the net shrinkage."""
        others = closed - self.size
        ahead = self.power_ahead
        gone = opened - traded - closed
        behind = max(0.0, opened - traded - self.size - ahead)
        if gone > 0 and ahead > EPS:
            ahead -= gone * ahead**2 / (ahead**2 + behind**2)
        self.power_ahead = max(0.0, min(ahead, others))
        self.trades_ahead = max(0, min(self.trades_ahead, others))
        if self.power_ahead + EPS < max(0, self.trades_ahead):
            self.power_removed_ahead = True


def maker_gaps(w):
    """Index unresolved maker prints by order ID and timestamp, not by price touch."""
    raw = defaultdict(Decimal)
    tied = defaultdict(Decimal)
    raw_blocks, tied_blocks = defaultdict(set), defaultdict(set)
    maker_ids = defaultdict(set)
    for t in w['trades']:
        if not t['crossed']:
            stamp = millis(t['timestamp'])
            key = (t['order_id'], t['side'], dec(t['price']), stamp)
            raw[key] += dec(t['size'])
            if isinstance(t.get('bn'), int):
                raw_blocks[key].add(t['bn'])
            maker_ids[stamp].add(t['order_id'])
    for block, stamp, rows in w['blocks']:
        for r in rows:
            matched = w['fills'].get(event_key(r))
            if matched:
                key = (r['oid'], r['side'], dec(r['price']), stamp)
                tied[key] += matched
                tied_blocks[key].add(block)
    for key in tied.keys() & raw_blocks.keys():
        if tied_blocks[key] != raw_blocks[key]:
            raise GapError('Maker trade block number contradicts its matched diff')
    missing = defaultdict(list)
    for (oid, side, price, stamp), size in raw.items():
        if tied[oid, side, price, stamp] != size:
            missing[oid].append(stamp)
    return {oid: sorted(ts) for oid, ts in missing.items()}, maker_ids


def unresolved(missing, oid, start, end):
    stamps = missing.get(oid, ())
    i = bisect_left(stamps, start)
    return i < len(stamps) and stamps[i] <= end


def traded_sizes(w):
    """Every maker trade by block, side and price, whether or not it ties to one exact order change.

    A trade with no order change at all did not come from the book (a backstop transfer, for example).
    """
    changed = defaultdict(set)
    for block, stamp, rows in w['blocks']:
        for r in rows:
            if r['diff_type'] != 'new':
                changed[r['oid'], r['side'], dec(r['price']), stamp].add(block)
    sizes, left_out = defaultdict(Counter), 0
    for t in w['trades']:
        if not t['crossed']:
            level = t['side'], dec(t['price'])
            blocks = changed.get((t['order_id'], *level, millis(t['timestamp'])))
            if not blocks:
                left_out += 1
                continue
            if isinstance(t.get('bn'), int):
                blocks = blocks & {t['bn']}
            if len(blocks) != 1:
                raise GapError('A maker trade does not point to one block of order changes')
            sizes[min(blocks)][level] += lots(dec(t['size']))
    return sizes, left_out


def replay(w):
    """Return scored intervals, exclusions, venue-order diagnostics and midpoint history."""
    book = w['opening'].copy()
    live, totals = {}, {lv: lots(sum(q.values())) for lv, q in book.levels.items()}
    prices = {side: sorted(p for s, p in totals if s == side) for side in 'AB'}
    done, mids = [], []
    waiting = {'A': [], 'B': []}  # really filled, no trade beyond the price yet
    missing, raw_makers = maker_gaps(w)
    excluded, checks = Counter(), Counter()
    sizes, checks['maker_trades_without_an_order_change'] = traded_sizes(w)
    for block, stamp, rows in w['blocks']:
        fresh, opened, filled_here = {}, {}, []
        vol = sizes.get(block, Counter())
        extremes = {side: pick((p for s, p in vol if s == side), default=None) for side, pick in (('B', min), ('A', max))}
        so_far = set()  # levels traded so far in the block, in the order of the diffs
        trade_seqs = [row['seq'] for row in rows if event_key(row) in w['fills']]
        for row in rows:
            oid, kind, level = row['oid'], row['diff_type'], level_of(row)
            prior = book.locations.get(oid)
            new_oid = kind == 'new' and not book.seen(oid)
            traded = lots(w['fills'].get(event_key(row), 0))
            before = row.get('insert_before')
            targets = live.get(prior, {})
            order = targets.get(oid)
            old, new = map(lots, book.apply(row))
            checks['size_increases_in_place'] += kind == 'update' and new > old
            if prior is not None:
                opened.setdefault(prior, totals[prior])
                totals[prior] -= old
                if not totals[prior]:
                    del totals[prior]
            if new:
                opened.setdefault(level, totals.get(level, 0))
                totals[level] = totals.get(level, 0) + new
            if traded:
                so_far.add(level)
            if (prior is not None and not new and old and not traded and trade_seqs
                    and oid not in raw_makers.get(stamp, ())):
                checks['nonmaker_removals_in_trade_blocks'] += 1
                checks['nonmaker_removals_after_first_trade_diff'] += row['seq'] > trade_seqs[0]
            if order and (kind == 'new' or old != new or traded):
                del targets[oid]
                if not targets:
                    del live[prior]
                if unresolved(missing, oid, order.joined, stamp):
                    excluded['unresolved_maker'] += 1
                else:
                    side, price = prior
                    if traded:
                        # Scored below on the whole block: its trades share one timestamp.
                        order.filled_at = stamp
                        filled_here.append(order)
                        checks['first_fill_events_smaller_than_resting_size'] += traded < old
                    else:
                        reason = ('reprice' if kind == 'new' and prior != level else
                                  'replacement' if kind == 'new' else 'remove' if not new else 'resize')
                        checks[f'unfilled_exit_{reason}'] += 1
                        if reason == 'remove' and 'touch' not in order.hits and any(
                                s == side and (p == price or past(side, price, p)) for s, p in so_far):
                            checks['extra_touch_if_trades_before_removal_counted'] += 1
                    done.append((order, stamp, block, bool(traded)))
            if new_oid:
                fresh[oid] = level
            if kind == 'new' and before is not None and level in live:
                after = False
                for resting in book.levels[level]:
                    if resting == oid:
                        after = True
                    elif after and resting in live[level]:
                        target = live[level][resting]
                        target.ahead_insert = True
                        checks['ahead_insert_target_pairs'] += 1
                        checks['ahead_insert_target_pairs_under_400ms'] += stamp - target.joined < 400
        for order in filled_here:
            side, price = order.level
            order.observe(block, stamp, vol[order.level], past(side, price, extremes[side]))
            waiting[side].append(order)
        for side, edge in extremes.items():
            if edge is not None and waiting[side]:
                still = []
                for order in waiting[side]:
                    if past(side, order.level[1], edge):
                        order.through_lag = stamp - order.filled_at
                    else:
                        still.append(order)
                waiting[side] = still
        for level, targets in live.items():
            side, price = level
            if level not in opened and extremes[side] is None:
                continue
            traded, through = vol[level], past(side, price, extremes[side])
            if traded or through:
                for order in targets.values():
                    order.observe(block, stamp, traded, through)
            if level in opened:
                for order in targets.values():
                    order.close(traded, opened[level], totals[level])
        # Update price ranks only for levels that opened or disappeared in this block.
        for (side, price), size in opened.items():
            present = (side, price) in totals
            if present and not size:
                insort(prices[side], price)
            elif size and not present:
                prices[side].pop(bisect_left(prices[side], price))
        bids, asks = prices['B'], prices['A']
        if fresh:
            for side, top in (('B', reversed(bids[-5:])), ('A', asks[:5])):
                for rank, price in enumerate(top, 1):
                    level = side, price
                    ahead = 0
                    for oid, size in book.levels[level].items():
                        size = lots(size)
                        if fresh.get(oid) == level:
                            live.setdefault(level, {})[oid] = Order(level, rank, stamp, size, ahead, ahead)
                        ahead += size
        mids.append((stamp, (float(bids[-1] + asks[0]) / 2) if bids and asks else None))
    for targets in live.values():
        for oid, order in targets.items():
            if unresolved(missing, oid, order.joined, w['end']):
                excluded['unresolved_maker'] += 1
                continue
            excluded['still_resting'] += 1
            for rule in order.hits:  # claimed, but the window ended before the order did
                checks[f'still_resting_claimed_by_{rule}'] += 1
    return done, excluded, checks, mids


def price_groups(rank):
    return ('best_price' if rank == 1 else 'prices_2_to_5', 'best_5_prices')


def age_group(ms):
    return AGES[0] if ms < 1_000 else AGES[1] if ms <= 10_000 else AGES[2]


def markout(order, stamp, times, mids, end):
    target = stamp + 10_000
    i = bisect_right(times, target) - 1
    if target > end or i < 0 or mids[i][1] is None:
        return None
    side, price = order.level
    return (mids[i][1] / float(price) - 1) * 10_000 * (1 if side == 'B' else -1)


def empty_metrics():
    return {'orders': 0, 'filled': 0, 'markout_n': 0, 'markout_sum_bp': 0.0, 'followed_60s': 0,
            **{f'through_within_{ms}ms': 0 for ms in LAGS},
            'rules': {r: dict(claimed=0, correct=0, early=0, markout_n=0, markout_sum_bp=0.0,
                              claims_not_supported_at_full_size=0,
                              false_with_ahead_insert=0,
                              false_with_power_ahead_reduction=0) for r in RULES}}


def finalize(m):
    m['markout_10s_bp'] = m['markout_sum_bp'] / m['markout_n'] if m['markout_n'] else None
    for r in m['rules'].values():
        r['false'] = r['claimed'] - r['correct']
        r['missed'] = m['filled'] - r['correct']
        r['precision'] = r['correct'] / r['claimed'] if r['claimed'] else None
        r['recall'] = r['correct'] / m['filled'] if m['filled'] else None
        r['markout_10s_bp'] = r['markout_sum_bp'] / r['markout_n'] if r['markout_n'] else None


def collect(entries, mids, end):
    by = {g: empty_metrics() for g in GROUPS}
    aging = {g: {age: empty_metrics() for age in AGES} for g in GROUPS}
    times = [stamp for stamp, _ in mids]
    for order, stamp, block, filled in entries:
        actual = markout(order, stamp, times, mids, end) if filled else None
        claims = [(name, hit, markout(order, hit[1], times, mids, end)) for name, hit in order.hits.items()]
        age = age_group(stamp - order.joined)
        for g in price_groups(order.rank):
            for m in (by[g], aging[g][age]):
                m['orders'] += 1
                m['filled'] += filled
                if filled and end - stamp >= LAGS[-1]:
                    m['followed_60s'] += 1
                    for ms in LAGS:
                        m[f'through_within_{ms}ms'] += order.through_lag is not None and order.through_lag <= ms
                if actual is not None:
                    m['markout_n'] += 1
                    m['markout_sum_bp'] += actual
                for name, (at, _, not_full, ahead_insert, power_reduction), value in claims:
                    r = m['rules'][name]
                    r['claimed'] += 1
                    r['correct'] += filled
                    r['early'] += filled and at < block
                    r['claims_not_supported_at_full_size'] += not_full
                    r['false_with_ahead_insert'] += not filled and ahead_insert
                    r['false_with_power_ahead_reduction'] += not filled and power_reduction
                    if value is not None:
                        r['markout_n'] += 1
                        r['markout_sum_bp'] += value
    for g in GROUPS:
        finalize(by[g])
        for a in AGES:
            finalize(aging[g][a])
    return by, aging


def score(w, symbol, start, minutes):
    entries, excluded, diagnostics, mids = replay(w)
    groups, ages = collect(entries, mids, w['end'])
    return {'symbol': symbol, 'start': utc(millis(start)), 'minutes': minutes,
            'excluded': {k: excluded[k] for k in ('unresolved_maker', 'still_resting')},
            'diagnostics': dict(sorted(diagnostics.items())), 'groups': groups, 'resting_time': ages,
            'diffs': w['diffs'], 'snapshots_matched': w['snapshots'], 'levels_matched': w['levels_checked'],
            'maker_matching': w['matching']}


def pool(metrics):
    result = empty_metrics()
    for m in metrics:
        for key in result.keys() - {'rules'}:
            result[key] += m[key]
        for name, rule in result['rules'].items():
            for key in rule:
                rule[key] += m['rules'][name][key]
    finalize(result)
    return result


def summarize(windows):
    def pooled_counter(key):
        merged = Counter()
        for w in windows:
            merged.update(w[key])
        return dict(sorted(merged.items()))

    groups = {g: pool(w['groups'][g] for w in windows) for g in GROUPS}
    paired = {}
    for g in GROUPS:
        paired[g] = {}
        for rule in RULES:
            gaps = [w['groups'][g]['rules'][rule]['markout_10s_bp'] - w['groups'][g]['markout_10s_bp']
                    for w in windows if w['groups'][g]['markout_10s_bp'] is not None
                    and w['groups'][g]['rules'][rule]['markout_10s_bp'] is not None]
            paired[g][rule] = dict(windows=len(gaps), higher=sum(x > 0 for x in gaps),
                                   lower=sum(x < 0 for x in gaps), equal=sum(x == 0 for x in gaps),
                                   mean_window_gap_bp=sum(gaps) / len(gaps) if gaps else None)
    return {'windows': len(windows), 'excluded': pooled_counter('excluded'), 'diagnostics': pooled_counter('diagnostics'),
            'usage': pooled_counter('usage'), 'groups': groups, 'paired_markouts': paired,
            'resting_time': {g: {a: pool(w['resting_time'][g][a] for w in windows) for a in AGES} for g in GROUPS}}


def draw(total, windows, out):
    """Two phone-width SVGs in the same ink, grid and green/amber palette as queue-estimators."""
    group = total['groups']['best_5_prices']
    labels = ('Real fills', 'Touch', 'Trade-through', 'Trades-only queue', 'Power-2 queue')
    subtitle = (f"{len(windows)} × 10 min · BTC, ETH, SOL · Dec 10 to 21, 2026" if len(windows) > 1 else
                f"{windows[0]['symbol']} · {windows[0]['minutes']}-min window · {windows[0]['start'][:16].replace('T', ' ')} UTC")
    counts = [group['filled']] + [group['rules'][r]['claimed'] for r in RULES]
    for is_markout in (False, True):
        values = ([group['markout_10s_bp']] + [group['rules'][r]['markout_10s_bp'] for r in RULES] if is_markout else counts)
        title = 'Average result after 10 seconds' if is_markout else 'How often each rule claims a fill'
        note = ('Order price to midpoint 10 s after fill or claim · bp' if is_markout else
                'Green: the order really filled. Amber: it did not.')
        file = 'markout_10s.svg' if is_markout else 'fills_by_rule.svg'
        svg = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 360 382" role="img" '
               'aria-labelledby="title desc" font-family="Geist,DejaVu Sans,Arial,sans-serif">',
               f'<title id="title">{escape(title)}</title>',
               f'<desc id="desc">{escape(note + ". " + "; ".join(f"{l}: {v}" for l, v in zip(labels, values)))}</desc>',
               '<rect width="360" height="382" fill="white"/>']

        def text(x, y, value, size=13, color=oxa.INK, extra=''):
            svg.append(f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" {extra}>{escape(value)}</text>')

        text(16, 28, title, 19, extra='font-weight="700"')
        text(16, 49, note, 12, '#4B5563')
        text(16, 67, 'Best five prices at order entry', 12, '#4B5563')
        lo = min([0] + [v for v in values if v is not None])
        hi = max([0] + [v for v in values if v is not None])
        def x(v):
            return 16 + 328 * (v - lo) / (hi - lo or 1)

        for i, (label, value) in enumerate(zip(labels, values)):
            y = 96 + 46 * i
            text(16, y, label)
            formatted = (('No 10 s marks' if counts[i] else 'None') if value is None
                         else f'{value:+.2f} bp' if is_markout else f'{value:,}' if not i or not value
                         else f"{value:,} ({group['rules'][RULES[i - 1]]['precision']:.1%} right)")
            text(344, y, formatted, extra='text-anchor="end" font-weight="700"')
            svg.append(f'<rect x="16" y="{y+8}" width="328" height="12" fill="#F3F4F6"/>')
            if value is not None:
                color = (oxa.INK if i == 0 else '#9CA3AF') if is_markout else oxa.GREEN if i == 0 else oxa.AMBER
                svg.append(f'<rect x="{min(x(0), x(value)):.2f}" y="{y+8}" width="{abs(x(value)-x(0)):.2f}" height="12" fill="{color}"/>')
                if i and not is_markout:
                    right = group['rules'][RULES[i - 1]]['correct']
                    svg.append(f'<rect x="{x(0):.2f}" y="{y+8}" width="{x(right)-x(0):.2f}" height="12" fill="{oxa.GREEN}"/>')
            if is_markout:
                svg.append(f'<path d="M{x(0):.2f},{y+7}v14" stroke="#4B5563"/>')
        if is_markout:
            zero_anchor = 'start' if x(0) <= 20 else 'end' if x(0) >= 340 else 'middle'
            text(x(0), 323, '0 bp', 10, '#4B5563', f'text-anchor="{zero_anchor}"')
            if lo < 0 < hi:
                text(16, 323, '← price moved against the order', 10, '#4B5563')
                text(344, 323, 'in its favor →', 10, '#4B5563', 'text-anchor="end"')
        text(16, 346, subtitle, 11, '#4B5563')
        text(16, 365, 'Source: 0xArchive Hyperliquid L4 and trades', 11, '#4B5563')
        (out / file).write_text('\n'.join(svg + ['</svg>']) + '\n')


def main(client_factory=oxa.Client, observe_window=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--symbol', help='default: SOL')
    parser.add_argument('--start', help=f'timestamp with UTC offset; default: {DEFAULT_START}')
    parser.add_argument('--minutes', type=int, help='even number, 4 to 20; default: 10')
    parser.add_argument('--published', action='store_true', help='run the 18 fixed benchmark windows')
    parser.add_argument('--cache-dir', type=Path, default=HERE / 'data/cache')
    parser.add_argument('--keep-cache', action='store_true', help='keep raw API pages after scoring')
    parser.add_argument('--out', type=Path, help='default: output, or data/run without --published')
    args = parser.parse_args()
    if args.published and any(v is not None for v in (args.symbol, args.start, args.minutes)):
        parser.error('--published runs fixed windows; drop --symbol, --start and --minutes')
    symbol = args.symbol if args.symbol is not None else 'SOL'
    start = args.start if args.start is not None else DEFAULT_START
    minutes = args.minutes if args.minutes is not None else 10
    if minutes not in range(4, 21, 2):
        parser.error('--minutes must be an even number from 4 to 20')
    if not re.fullmatch(r'[A-Za-z0-9_:@-]+', symbol):
        parser.error('Invalid market symbol')
    try:
        millis(start)
    except ValueError as exc:
        parser.error(str(exc))
    out = args.out or HERE / ('output' if args.published else 'data/run')
    args.cache_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    windows = []

    def run(market, when, directory):
        client = client_factory(directory)
        try:
            raw = load(client, market, millis(when), minutes)
            result = score(raw, market, when, minutes)
            result['usage'] = dict(empty_cache_api_requests=client.requests, empty_cache_estimated_credits=client.credits)
            if observe_window:
                observe_window(raw, result, client)
            return result
        finally:
            client.session.close()

    try:
        for market, when in PUBLISHED if args.published else [(symbol, start)]:
            tag = f'{market}-{millis(when)}-{minutes}'
            if args.keep_cache:
                result = run(market, when, args.cache_dir / tag)
            else:
                with TemporaryDirectory(prefix=tag + '-', dir=args.cache_dir) as directory:
                    result = run(market, when, directory)
            windows.append(result)
            g = result['groups']['best_5_prices']
            print(f"{market} {result['start']}  {g['orders']:,} scored  {g['filled']:,} real fills  "
                  f"{g['rules']['touch']['claimed']:,} touch claims", flush=True)
    except GapError as exc:
        parser.exit(1, f'GapError: {exc}\n')
    total = summarize(windows)
    out.mkdir(parents=True, exist_ok=True)
    kept = [{k: v for k, v in w.items() if k != 'resting_time'} for w in windows]
    (out / 'summary.json').write_text(json.dumps({'total': total, 'windows': kept}, indent=1, allow_nan=False) + '\n')
    draw(total, windows, out)
    print(f"{total['usage']['empty_cache_api_requests']:,} API pages, "
          f"about {total['usage']['empty_cache_estimated_credits']:,} credits from an empty cache")


if __name__ == '__main__':
    main()
