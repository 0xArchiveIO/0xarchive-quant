"""Compare two equal-weight baskets: python backtest.py"""
import argparse
import csv
import json
from math import fsum
from pathlib import Path

from history import Archive, DAY, SNAPSHOT, START, STOP, load, require


def basket(prices, exits, start, stop):
    """Rebalance long at the open, value at the next open or final mark."""
    equity = peak = 1.0
    drawdown = 0.0
    day = start
    path = []
    while day < stop:
        returns = []
        for name, bars in prices.items():
            event = exits.get(name)
            # Only yesterday's activity and settlements already observed affect admission.
            if day - DAY not in bars or (event and event[0] < day):
                continue
            entry = bars[day]['open']
            if event and event[0] == day:
                mark = event[1]  # automatically settled; cash until next rebalance
            elif day + DAY == stop:
                mark = bars[day]['close']
            else:
                mark = bars[day + DAY]['open']
            returns.append(mark / entry - 1)
        require(returns, f'empty basket on {day}')
        equity *= 1 + fsum(returns) / len(returns)
        peak = max(peak, equity)
        drawdown = min(drawdown, equity / peak - 1)
        path.append((day, len(returns), 100 * (equity - 1)))
        day += DAY
    return path, {'return_pct': 100 * (equity - 1), 'max_drawdown_pct': 100 * drawdown}


def compare(prices, exits):
    current = {s: prices[s] for s in SNAPSHOT['survivors']}
    full, a = basket(prices, exits, START, STOP)
    kept, b = basket(current, {}, START, STOP)
    rows = []
    for (day, n, r), (other, m, q) in zip(full, kept, strict=True):
        require(day == other and n >= m, 'misaligned paths')
        rows.append((day, n, m, r, q, q - r))
    omitted = {name: str(event[0]) for name, event in exits.items()}
    additions = {name: str(min(bars) + DAY) for name, bars in prices.items() if min(bars) >= START}
    require(set(omitted) == set(SNAPSHOT['omitted']), 'missing or unexpected delisted history')
    require(len(prices) == len(current) + len(omitted), 'unclassified market')
    return rows, {
        'first_day_utc': str(START), 'last_day_utc': str(STOP - DAY), 'days': len(rows),
        'snapshot_utc': SNAPSHOT['as_of'], 'catalog_size': len(SNAPSHOT['survivors']) + len(SNAPSHOT['delisted']),
        'distinct_markets': len(prices), 'distinct_survivors': len(current),
        'initial_counts': list(rows[0][1:3]), 'final_counts': list(rows[-1][1:3]),
        'first_eligible_day_new_listings': additions, 'omitted_last_trade_day': omitted,
        'omitted_count': len(omitted), 'point_in_time': a, 'survivors': b,
        'new_listing_count': len(additions),
        'gap_extremes_pp': {k: {'day': str(row[0]), 'gap': row[-1]} for k, row in (
            ('min', min(rows, key=lambda x: x[-1])), ('max', max(rows, key=lambda x: x[-1])))},
        'survivors_minus_point_in_time_pp': {
            'return': b['return_pct'] - a['return_pct'],
            'max_drawdown': b['max_drawdown_pct'] - a['max_drawdown_pct']},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--chart-only', action='store_true',
                        help='redraw the chart from the saved basket paths without a key')
    args = parser.parse_args()
    from chart import draw
    out = Path('data')
    out.mkdir(exist_ok=True)
    if args.chart_only:
        draw(Path('baskets.csv'), out / 'comparison.png')
        return
    client = Archive()
    prices, exits, floors = load(client)
    rows, report = compare(prices, exits)
    report.update(archive_pages=client.requests, estimated_credits=client.credits,
                  capability_floors_utc=floors, verified_terminal_markets=len(exits))
    with (out / 'baskets.csv').open('w', newline='') as f:
        writer = csv.writer(f, lineterminator='\n')
        writer.writerow(['holding_day_utc', 'point_in_time_n', 'survivors_n',
                         'point_in_time_pct', 'survivors_pct', 'gap_pp'])
        writer.writerows(rows)
    draw(out / 'baskets.csv', out / 'comparison.png')
    text = json.dumps(report, indent=2, allow_nan=False)
    (out / 'summary.json').write_text(text + '\n')
    print(text)
    print(client.receipt())


if __name__ == '__main__':
    main()
