"""Aggregate-depth comparison and sibling-style line charts."""
from collections import defaultdict
from datetime import datetime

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
    lower = [float(r['l2_scenario_lower']) for r in rows]
    upper = [float(r['l2_scenario_upper']) for r in rows]
    total = [float(r['level_total_size']) for r in rows]
    ahead = [float(r['l4_size_ahead']) for r in rows]
    slate = '#475569'
    joined = datetime.fromisoformat(rows[0]['timestamp'])
    heading = f'Queue ahead of one Hyperliquid {symbol} {"bid" if side == "B" else "ask"}, {price},'
    date = f'{joined:%b} {joined.day}, {joined:%Y %H:%M} UTC'
    title = f'{heading} {date}'
    subtitle = 'L4 data tracks the size ahead order by order. Total depth leaves a wide range.'
    footer = 'Data: 0xArchive REST API · Hyperliquid L4 book, diffs and trades · values at block closes'

    fig, ax = plt.subplots(figsize=(10, 6.5))
    fig.subplots_adjust(left=0.14, right=0.96, bottom=0.223, top=0.57)
    fig.text(0.035, 0.965, f'{heading}\n{date}', va='top', fontfamily='DejaVu Sans', fontsize=19,
             fontweight='bold', color=oxa.INK)
    fig.text(0.035, 0.848, subtitle, va='top', fontsize=17, color=slate)
    fig.text(0.035, 0.033, footer, va='bottom', fontsize=14, color=slate)

    band = ax.fill_between(x, lower, upper, step='post', color='#fbefdd', linewidth=0,
                           zorder=1, label='Between the two depth-only estimates')
    depth, = ax.step(x, total, where='post', color='#9299a1', linewidth=1.35, label='Total size at this price')
    behind, = ax.step(x, upper, where='post', color='#d97706', linewidth=2.2, linestyle='--',
                      label='Depth-only estimate, every cancel behind you')
    before, = ax.step(x, lower, where='post', color=slate, linewidth=2.1, linestyle=':', zorder=3,
                      label='Depth-only estimate, every cancel ahead of you')
    actual, = ax.step(x, ahead, where='post', color='#111111', linewidth=3.2, zorder=4,
                      label='Actual queue ahead (L4)')
    fig.legend(handles=[band, behind, before, actual, depth], loc='upper left', bbox_to_anchor=(0.035, 0.792),
               ncols=2, fontsize=15.5, frameon=False, borderaxespad=0, handlelength=1.5, handletextpad=0.5,
               columnspacing=0.7, labelspacing=0.35)

    ax.plot(x[-1], ahead[-1], 'o', color='#16a34a', markersize=8, clip_on=False, zorder=5)
    ax.annotate(f'Filled at {x[-1]:.2f} s', (x[-1], ahead[-1]), xytext=(9, 12), textcoords='offset points',
                va='bottom', fontsize=16, color=oxa.INK)
    ax.set_xlabel('Seconds after the order joined', fontsize=18, labelpad=8)
    ax.set_ylabel(f'{symbol} ahead in the queue', fontsize=18, labelpad=12)
    ax.set_xlim(-x[-1] * 0.018, x[-1] * 1.25)
    ax.set_ylim(bottom=0)
    ax.locator_params(axis='y', nbins=5)
    ax.tick_params(labelsize=16, labelcolor=slate, length=0, pad=7)
    ax.spines[['left', 'right', 'top']].set_visible(False)
    ax.spines['bottom'].set_color(oxa.GRID)
    ax.grid(False, axis='x')
    oxa.thousands(ax)
    fig.savefig(out / 'queue_ahead.png', dpi=160, bbox_inches=fig.bbox_inches,
                metadata={'Title': title, 'Description': f'{subtitle} {footer}'})
    plt.close(fig)
