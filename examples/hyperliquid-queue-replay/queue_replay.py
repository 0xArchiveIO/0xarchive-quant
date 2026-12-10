"""Validate Hyperliquid L4 replay against full snapshots at block boundaries."""
import argparse
import csv
import json
from pathlib import Path

import oxa
from chart import L2_METHOD, draw, project
from replay import Book, GapError, compare, dec, level_of, match_makers, millis, ordered_blocks, utc
from study import Capture, RULE, candidates, event_counts, make_fixture, snapshot_rows, verify_fixture


HERE = Path(__file__).resolve().parent
MINUTE_MS = 60_000


def snapshot(client, path, timestamp):
    data = client.get(path, {'timestamp': timestamp}, kind='l4')['data']
    rows = data['bids'] + data['asks']
    if len(data['bids']) != data['bid_count'] or len(data['asks']) != data['ask_count']:
        raise GapError(f'Incomplete full snapshot at {utc(timestamp)}')
    return data['last_block_number'], Book.from_snapshot(rows)


def checkpoint_result(book, expected, time, block):
    try:
        positions = compare(book, expected)
    except GapError as exc:
        raise GapError(f'Checkpoint {utc(time)} (block {block}): {exc}') from exc
    return {
        'timestamp': utc(time), 'last_block_number': block,
        'api_orders': len(expected.locations), 'api_levels': len(expected.levels),
        'membership_and_size_exact': True, 'exact_levels': len(expected.levels) - len(positions),
        'position_exact': not positions,
        'position_only_mismatched_levels': [{'side': side, 'price': str(price)} for side, price in sorted(positions)],
    }


def verify(client, symbol, start, end, capture=None):
    """Validate stream order before applying and compare only full blocks."""
    path = f'/v1/hyperliquid/orderbook/{symbol}/l4'
    base, book = snapshot(client, path, start)
    if capture is not None:
        capture.initialize(base, book)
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
                    oid = row['oid']
                    was_seen = book.seen(oid)
                    old_level = book.locations.get(oid)
                    old_size, new_size = book.apply(row)
                    if capture is not None:
                        capture.record(row, old_level, old_size, new_size, was_seen)
                    count += 1
                if capture is not None:
                    capture.after_block(block, rows, book)
            pending = next(blocks, None)
        results.append(checkpoint_result(book, expected, time, target))
        if capture is not None:
            capture.api_checkpoints[time] = (target, expected)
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
    return {
        'symbol': symbol, 'window': [utc(start), utc(end)], 'applied_diffs': count,
        't0_block': base, 'checkpoints': results,
        'echo_after_removal': sum(book.echoes.values()),
        'echo_causes': {f'{kind}_after_{cause}': n for (kind, cause), n in sorted(book.echoes.items())},
        'new_reprices': book.reprices, 'insert_before_tail_fallbacks': book.tail_fallbacks,
    }


def pick_target(client, symbol, capture, ranked):
    """Require timestamp snapshots to land on the actual join and fill blocks."""
    path = f'/v1/hyperliquid/orderbook/{symbol}/l4'
    rejected = []
    for winner in ranked:
        level = level_of(winner['join'])
        book = Book.from_snapshot(row for level_key, queue in capture.initial.items()
                                  for row in snapshot_rows(level_key, queue))
        stream = iter(capture.raw_blocks)
        receipt = []
        for label in ('join', 'fill'):
            boundary = winner[label]['block_number']
            time = capture.block_times[boundary]
            if time not in capture.api_checkpoints:
                capture.api_checkpoints[time] = snapshot(client, path, time)
            block, expected = capture.api_checkpoints[time]
            if block != boundary:
                reason = f'{label} snapshot resolved to block {block}, not {boundary}'
                break
            for current, events in stream:
                for row in events:
                    book.apply(row)
                if current == boundary:
                    break
            result = checkpoint_result(book, expected, time, block)
            result['kind'] = label
            if any((p['side'], dec(p['price'])) == level for p in result['position_only_mismatched_levels']):
                reason = f'within-level position mismatch at {label} block {block}'
                break
            receipt.append(result)
        else:
            return winner, receipt, expected.levels.get(level, {}), rejected
        rejected.append({'oid': winner['join']['oid'], 'reason': reason})
    raise GapError(f'No ranked target passed both join and fill checkpoint verification: {rejected}')


def save_json(path, body):
    path.write_text(json.dumps(body, indent=2, allow_nan=False) + '\n')


def save_csv(path, rows):
    with path.open('w', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=rows[0].keys(), lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


def run(client, symbol, start, end, side, out, fixture_out):
    capture = Capture((start + end) // 2, side)
    summary = verify(client, symbol, start, end, capture)
    trades = list(client.pages(f'/v1/hyperliquid/trades/{symbol}', {'start': start + 1, 'end': end, 'limit': 50_000}))
    matched, trade_stats = match_makers(trades, capture.reductions)
    bad_levels = {(item['side'], dec(item['price'])) for check in summary['checkpoints']
                  for item in check['position_only_mismatched_levels']}
    ranked, funnel = candidates(capture, matched, bad_levels)
    winner, boundaries, end_queue, rejected = pick_target(client, symbol, capture, ranked)
    verification = sorted(summary['checkpoints'] + boundaries, key=lambda result: result['timestamp'])
    level = level_of(winner['join'])
    for report in verification:
        report.setdefault('kind', 'periodic')
        report['target_level_exact'] = True  # periodic and boundary mismatches were excluded from selection
        _, api_book = capture.api_checkpoints[millis(report['timestamp'])]
        report['target_level_api_orders'] = len(api_book.levels.get(level, {}))
    join, fill = winner['join'], winner['fill']
    fixture = make_fixture(capture, winner, end_queue, symbol, start, capture.block_times[fill['block_number']])
    verify_fixture(fixture)
    depth = project(winner, trades)
    scenario_misses = sum(not dec(r['l2_scenario_lower']) <= dec(r['l4_size_ahead']) <= dec(r['l2_scenario_upper'])
                          for r in depth if r['block_number'] is not None)
    summary.update({
        'checkpoints': verification,
        'checkpoint_counts': {'independent_checkpoints': len(verification),
                              'membership_and_size_exact': sum(r['membership_and_size_exact'] for r in verification),
                              'full_book_position_exact': sum(r['position_exact'] for r in verification),
                              'target_level_exact': sum(r['target_level_exact'] for r in verification)},
        'side': level[0], 'price': str(level[1]), 'target_oid': join['oid'], 'target_initial_size': str(dec(join['new_size'])),
        'join': {'timestamp': join['timestamp'], 'block': join['block_number'], 'seq': join['seq']},
        'fill': {'timestamp': fill['timestamp'], 'block': fill['block_number'], 'seq': fill['seq']},
        'time_to_fill_ms': millis(fill['timestamp']) - millis(join['timestamp']),
        'event_counts': event_counts(winner), 'trace_rows': len(winner['trace']),
        'selection': {'rule': RULE, 'candidate_count': len(ranked), 'win_score': winner['score'],
                      'rejected_at_join_or_fill_snapshot': rejected, **funnel},
        'trade_join': {'trade_rows': len(trades), **trade_stats,
                       'method': 'Exact maker OID, side, price and UTC millisecond, reconciled in one block by quantity.'},
        'l2': {'method': L2_METHOD, 'rows': len(depth), 'block_closes_outside_illustrative_scenarios': scenario_misses,
               'first_block_l4_size_ahead': depth[0]['l4_size_ahead'],
               'first_block_level_total_size': depth[0]['level_total_size'],
               'same_price_side_maker_quantity': str(sum(dec(r['same_side_trade_size']) for r in depth))},
        'usage': {'empty_cache_api_requests': client.requests, 'empty_cache_estimated_credits': client.credits},
    })
    out.mkdir(parents=True, exist_ok=True)
    fixture_out.parent.mkdir(parents=True, exist_ok=True)
    draw(out, symbol, level[0], level[1], depth)
    save_csv(out / 'queue_trace.csv', winner['trace'])
    save_csv(out / 'level_depth.csv', depth)
    save_json(fixture_out, fixture)
    save_json(out / 'summary.json', summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--symbol', default='SOL')
    parser.add_argument('--start', default='2026-12-09T12:00:00Z', help='RFC3339 timestamp with offset')
    parser.add_argument('--minutes', type=int, default=10)
    parser.add_argument('--side', type=str.upper, choices=('B', 'A'), help='Restrict target to bids (B) or asks (A)')
    parser.add_argument('--cache-dir', default=HERE / 'data/cache', type=Path)
    parser.add_argument('--out', default=HERE / 'output', type=Path)
    parser.add_argument('--fixture-out', default=HERE / 'fixtures/target_level.json', type=Path)
    args = parser.parse_args()
    if not 1 <= args.minutes <= 20:
        parser.error('--minutes must be 1–20')
    try:
        start = millis(args.start)
    except ValueError as exc:
        parser.error(str(exc))
    client = oxa.Client(args.cache_dir)
    try:
        summary = run(client, args.symbol, start, start + args.minutes * MINUTE_MS, args.side, args.out, args.fixture_out)
    except GapError as exc:
        parser.exit(1, f'GapError: {exc}\n{client.receipt()}\n{client.http_attempts} HTTP request(s) this run\n')
    print(f"Target {summary['target_oid']} filled in {summary['time_to_fill_ms']} ms; "
          f"{summary['checkpoint_counts']['target_level_exact']} exact target checkpoints; "
          f"{summary['trace_rows']} trace rows")
    print(client.receipt())
    print(f'{client.http_attempts} HTTP request(s) this run')


if __name__ == '__main__':
    main()
