"""Aggregate-depth comparison and sibling-style line charts."""
from collections import defaultdict

import oxa
from replay import ZERO, dec, level_of, millis, utc

L2_METHOD = (
    'Block-close total depth plus same-price/side maker prints counted once. The outer envelope is '
    '0 to visible depth minus the known size of our resting order; offsetting adds and pulls within a block '
    'can be hidden. For a narrower illustration calibrated to the L4 join-block value, treat other maker '
    'prints as queue progress, assign every unexplained net decrease ahead (lower) or behind (upper), '
    'and place net additions behind (lower) or potentially ahead (upper). L2 cannot identify ALO inserts. '
    'These scenarios are not universal bounds; the shaded depth-only envelope is.'
)


def scenario(previous_lower, previous_upper, old_available, available, prints):
    net_unexplained = available - old_available + prints
    lower = max(ZERO, previous_lower - prints + min(ZERO, net_unexplained))
    upper = max(ZERO, previous_upper - prints) + max(ZERO, net_unexplained)
    return min(available, lower), min(available, upper)


def project(winner, trades):
    """No resting OIDs are used for the L2 inputs beyond our own remaining size."""
    side, price = level_of(winner['join'])
    frames = winner['frames']
    first, last = frames[0][1], frames[-1][1]
    prints = defaultdict(lambda: ZERO)
    for trade in trades:
        time = millis(trade['timestamp'])
        if first <= time <= last and trade['crossed'] is False and (trade['side'], dec(trade['price'])) == (side, price):
            prints[time] += dec(trade['size'])
    # Trade-only timestamps do not create an L4 observation; carry forward
    # the last published depth/own size. Never invent a block for a print.
    times = iter(sorted(prints))
    next_print = next(times, None)
    rows = []
    previous = frames[0]
    lower = upper = previous[2]  # explicitly calibrated at the verified join close
    prev_available = previous[4] - previous[3]
    for i, frame in enumerate(frames):
        block, time, ahead, own, total = frame
        while next_print is not None and next_print < time:
            quantity = prints[next_print]
            lower, upper = scenario(lower, upper, prev_available, prev_available, quantity)
            rows.append(make_row(None, next_print, first, previous[2], previous[3], previous[4], quantity, lower, upper))
            next_print = next(times, None)
        quantity = ZERO
        if next_print == time:
            quantity = prints[time]
            next_print = next(times, None)
        available = total - own
        if own == 0:
            lower = upper = ZERO
        elif i:
            other_prints = max(ZERO, quantity - max(ZERO, previous[3] - own))
            lower, upper = scenario(lower, upper, prev_available, available, other_prints)
        rows.append(make_row(block, time, first, ahead, own, total, quantity, lower, upper))
        previous, prev_available = frame, available
    return rows


def make_row(block, time, first, ahead, own, total, prints, lower, upper):
    feasible_upper = total - own if own else ZERO
    if not ZERO <= ahead <= feasible_upper:
        raise ValueError('L4 quantity ahead cannot exceed visible external depth')
    return {'block_number': block, 'timestamp': utc(time), 'elapsed_ms': time - first,
            'level_total_size': str(total), 'same_side_trade_size': str(prints), 'own_size': str(own),
            'l4_size_ahead': str(ahead), 'l2_depth_only_lower': '0', 'l2_depth_only_upper': str(feasible_upper),
            'l2_scenario_lower': str(lower), 'l2_scenario_upper': str(upper)}


def draw(out, symbol, side, price, rows):
    plt = oxa.style()
    x = [r['elapsed_ms'] / 1000 for r in rows]
    values = lambda name: [float(r[name]) for r in rows]
    fig, (ax, depth) = plt.subplots(2, 1, sharex=True, figsize=(8.6, 6.6),
                                    gridspec_kw={'height_ratios': [2.2, 1]})
    ax.fill_between(x, values('l2_depth_only_lower'), values('l2_depth_only_upper'), step='post',
                    color=oxa.AMBER, alpha=0.12, label='L2-only envelope')
    ax.fill_between(x, values('l2_scenario_lower'), values('l2_scenario_upper'), step='post',
                    color=oxa.AMBER, alpha=0.15)
    ax.step(x, values('l2_scenario_lower'), where='post', color=oxa.AMBER, linewidth=1.3,
            linestyle=':', label='Cancels ahead*')
    ax.step(x, values('l2_scenario_upper'), where='post', color=oxa.AMBER, linewidth=1.3,
            linestyle='--', label='Cancels behind*')
    ax.step(x, values('l4_size_ahead'), where='post', color=oxa.INK, linewidth=2.1, label='L4 queue ahead')
    ax.plot(x[-1], 0, 'D', color=oxa.GREEN, markersize=5, clip_on=False, zorder=5)
    ax.annotate(f'Filled at {x[-1]:.2f} s', (x[-1], 0), xytext=(-10, 10), textcoords='offset points',
                ha='right', fontsize=11, color=oxa.INK)
    ax.set_title(f'Hyperliquid {symbol} queue ahead at {price} ({"bid" if side == "B" else "ask"})',
                 fontfamily='DejaVu Sans')
    ax.set_ylabel(f'Queue ahead ({symbol})')
    ax.legend(ncol=2, fontsize=11, loc='upper right')
    depth.step(x, values('level_total_size'), where='post', color=oxa.MUTED, linewidth=1.5, label='Total at price')
    nonzero = [(t, qty) for t, qty in zip(x, values('same_side_trade_size')) if qty]
    if nonzero:
        tx, ty = zip(*nonzero)
        depth.vlines(tx, 0, ty, colors=oxa.GREEN, linewidth=1.3)
        depth.plot(tx, ty, 'o', color=oxa.GREEN, markersize=4, label='Trades at price')
    depth.legend(fontsize=10, loc='upper right', ncol=2)
    depth.set_ylabel(f'Depth / trades ({symbol})')
    depth.set_xlabel('Seconds after join block')
    for axes in (ax, depth):
        oxa.thousands(axes)
        axes.set_ylim(bottom=0)
    fig.tight_layout()
    oxa.source_note(fig, 'Data: 0xArchive REST API · Block closes · *Scenarios anchored to L4 at join')
    fig.savefig(out / 'queue_ahead.png', metadata={'Title': f'Hyperliquid {symbol}: exact L4 queue ahead vs L2 depth envelope',
                                                  'Description': 'Black: L4 queue ahead. Amber: L2 envelope and modeled scenarios. '
                                                                 'Gray: total level depth. Green: trade prints and target fill.'})
    plt.close(fig)
