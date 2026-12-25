"""Load one window of L4 data and compare the replay with full API snapshots."""
from replay import Book, GapError, compare, dec, level_of, match_makers, millis, ordered_blocks, utc

MINUTE_MS = 60_000
MIN_MATCH = 0.95  # share of maker fill rows that must match an order change
QUEUE_PLACEMENT_FROM = '2026-07-21T17:00:00Z'  # first full minute of insert_before in the diffs


def check_sizes(sizes):
    for size in sizes:
        if size is None:
            continue
        amount = dec(size)
        if not amount.is_finite() or amount != round(amount, 5):
            raise GapError('Size is not finite on the 5-decimal grid this script handles')


def snapshot(client, path, timestamp):
    data = client.get(path, {'timestamp': timestamp}, kind='l4')['data']
    if len(data['bids']) != data['bid_count'] or len(data['asks']) != data['ask_count']:
        raise GapError(f'Incomplete full snapshot at {utc(timestamp)}')
    if millis(data['timestamp']) != timestamp or millis(data['block_time']) > timestamp:
        raise GapError(f'The API returned a snapshot for a different time than {utc(timestamp)}')
    check_sizes(order['size'] for order in data['bids'] + data['asks'])
    return data['last_block_number'], Book.from_snapshot(data['bids'] + data['asks'])


def load(client, symbol, start, minutes):
    """Return the opening book, every block of diffs, and which size decreases were maker fills.

    Every two minutes the rebuilt book must equal the API's full book: same orders, sizes and queue order."""
    if start < millis(QUEUE_PLACEMENT_FROM):
        raise GapError(f'Queue placement is recorded from {QUEUE_PLACEMENT_FROM}; choose a later --start')
    path, end = f'/v1/hyperliquid/orderbook/{symbol}/l4', start + minutes * MINUTE_MS
    base, book = snapshot(client, path, start)
    opening = Book.from_snapshot([{'oid': oid, 'side': side, 'price': str(price), 'size': str(size)}
                                  for (side, price), queue in book.levels.items() for oid, size in queue.items()])
    checks = [snapshot(client, path, t) for t in range(start + 2 * MINUTE_MS, end + 1, 2 * MINUTE_MS)]
    if [base] + [block for block, _ in checks] != sorted({base, *(block for block, _ in checks)}):
        raise GapError('Full snapshots are not in block order')
    diffs = client.pages(path + '/diffs', {'start': start + 1, 'end': end, 'limit': 10_000}, kind='l4')
    blocks, decreases, levels, count, pending = [], [], 0, 0, list(checks)

    def check_until(block):
        nonlocal levels
        while pending and (block is None or pending[0][0] < block):
            at, expected = pending.pop(0)
            wrong = compare(book, expected)
            if wrong:
                raise GapError(f'{len(wrong)} level(s) out of queue order at block {at}')
            levels += len(expected.levels)

    for block, rows in ordered_blocks(diffs):
        stamps = {millis(row['timestamp']) for row in rows}
        if len(stamps) != 1 or blocks and min(stamps) < blocks[-1][1]:
            raise GapError(f'Block {block} does not have one timestamp at or after the previous block')
        if not start < min(stamps) <= end or not base < block <= checks[-1][0]:
            raise GapError(f'Block {block} is outside the window')
        if any(row['coin'] != symbol for row in rows):
            raise GapError(f'Unexpected coin at block {block}')
        check_sizes(row['new_size'] for row in rows)
        check_until(block)
        for row in rows:
            old, new = book.apply(row)
            if row['diff_type'] != 'new' and old > new:
                decreases.append((row, old - new))
        count += len(rows)
        blocks.append((block, stamps.pop(), rows))
    check_until(None)
    trades = list(client.pages(f'/v1/hyperliquid/trades/{symbol}', {'start': start + 1, 'end': end, 'limit': 50_000}))
    if any(t['coin'] != symbol or not start < millis(t['timestamp']) <= end for t in trades):
        raise GapError(f'The API returned trades outside the {symbol} window')
    check_sizes(t['size'] for t in trades)
    if any(t['size'] is None or dec(t['size']) <= 0 for t in trades):
        raise GapError('Trades must have positive finite size')
    fills, matching = match_makers(trades, decreases)
    if (matching['maker_row_match_rate'] or 0) < MIN_MATCH:
        matched, rows = matching['maker_rows_matched_by_quantity_and_unique_block'], matching['maker_rows']
        raise GapError(f'{symbol} {utc(start)}: {matched:,} of {rows:,} maker fill rows match the diffs; '
                       f'at least {MIN_MATCH:.0%} must match to tell trades from cancels')
    return {'opening': opening, 'blocks': blocks, 'fills': fills, 'trades': trades, 'matching': matching,
            'end': end, 'diffs': count, 'snapshots': len(checks),
            'levels_checked': levels, 'maker_fill_match_rate': matching['maker_row_match_rate']}
