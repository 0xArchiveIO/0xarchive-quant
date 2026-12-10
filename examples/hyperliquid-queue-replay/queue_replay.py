"""Validate Hyperliquid L4 replay against full snapshots at block boundaries."""
import argparse
import json
from pathlib import Path

import oxa
from replay import Book, GapError, compare, millis, ordered_blocks, utc


HERE = Path(__file__).resolve().parent
MINUTE_MS = 60_000


def snapshot(client, path, timestamp):
    data = client.get(path, {'timestamp': timestamp}, kind='l4')['data']
    rows = data['bids'] + data['asks']
    if len(data['bids']) != data['bid_count'] or len(data['asks']) != data['ask_count']:
        raise GapError(f'Incomplete full snapshot at {utc(timestamp)}')
    return data['last_block_number'], Book.from_snapshot(rows)


def verify(client, symbol, start, end):
    """Validate stream order before applying and compare only full blocks."""
    path = f'/v1/hyperliquid/orderbook/{symbol}/l4'
    base, book = snapshot(client, path, start)
    checkpoints = iter([*range(start + 2 * MINUTE_MS, end, 2 * MINUTE_MS), end])
    time = next(checkpoints)
    target, expected = snapshot(client, path, time)
    if target < base:
        raise GapError('First checkpoint precedes T0 by block number')

    events = client.pages(path + '/diffs', {'start': start + 1, 'end': end, 'limit': 10_000}, kind='l4')
    blocks = iter(ordered_blocks(events))
    pending = next(blocks, None)
    count = 0
    results = []
    while True:
        while pending is not None and pending[0] <= target:
            block, rows = pending
            if block > base:
                for row in rows:
                    if row['coin'] != symbol:
                        raise GapError(f'Unexpected coin at block {block}')
                    book.apply(row)
                    count += 1
            pending = next(blocks, None)
        try:
            positions = compare(book, expected)
        except GapError as exc:
            raise GapError(f'Checkpoint {utc(time)} (block {target}): {exc}') from exc
        results.append({
            'timestamp': utc(time), 'last_block_number': target,
            'api_orders': len(expected.locations), 'exact_levels': len(expected.levels) - len(positions),
            'position_only_mismatched_levels': [{'side': side, 'price': str(price)}
                                                for side, price in sorted(positions)],
        })
        time = next(checkpoints, None)
        if time is None:
            break
        previous = target
        target, expected = snapshot(client, path, time)
        if target < previous:
            raise GapError(f'Checkpoint {utc(time)} precedes previous checkpoint by block number')
    if pending is not None:
        # The endpoint's last_block_number is authoritative for T1. Still
        # validate source ordering/duplicates for every returned diff.
        for _ in blocks:
            pass
    return {'symbol': symbol, 'window': [utc(start), utc(end)], 'applied_diffs': count, 'checkpoints': results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--symbol', default='SOL')
    parser.add_argument('--start', default='2026-12-09T12:00:00Z', help='RFC3339 timestamp with offset')
    parser.add_argument('--minutes', type=int, default=10)
    parser.add_argument('--cache-dir', default=HERE / 'data/cache', type=Path)
    args = parser.parse_args()
    if not 1 <= args.minutes <= 20:
        parser.error('--minutes must be 1–20')
    try:
        start = millis(args.start)
    except ValueError as exc:
        parser.error(str(exc))
    client = oxa.Client(args.cache_dir)
    try:
        print(json.dumps(verify(client, args.symbol, start, start + args.minutes * MINUTE_MS), indent=2))
    except GapError as exc:
        parser.exit(1, f'GapError: {exc}\n{client.receipt()}\n{client.http_attempts} HTTP request(s) this run\n')
    print(client.receipt())
    print(f'{client.http_attempts} HTTP request(s) this run')


if __name__ == '__main__':
    main()
