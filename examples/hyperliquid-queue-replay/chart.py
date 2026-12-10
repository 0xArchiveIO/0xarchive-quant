"""Aggregate-depth comparison and sibling-style line charts."""
from collections import defaultdict
from datetime import datetime

import oxa
from replay import GapError, ZERO, dec, level_of, millis, utc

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


class PlotRows(list):
    """Depth CSV rows plus nonserialized inputs for the chart annotations."""

    def __init__(self, trace, target_oid):
        super().__init__()
        self.trace = trace
        self.target_oid = target_oid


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
    rows = PlotRows(winner['trace'], winner['join']['oid'])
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


def callouts(rows):
    """Use the same rows that are exported to level_depth.csv and queue_trace.csv."""
    prefill = rows[-2]
    quantities = tuple(round(dec(prefill[k])) for k in ('l2_scenario_lower', 'l2_scenario_upper', 'l4_size_ahead'))
    cancelled = defaultdict(lambda: ZERO)
    for event in rows.trace:
        if event['event_kind'] == 'cancel_ahead':
            cancelled[event['block_number']] += dec(event['prior_size']) - dec(event['size'])
    # Join-block cancellations are already reflected in the first plotted observation.
    drop_index = max((i for i in range(1, len(rows) - 1) if cancelled[rows[i]['block_number']] > 0),
                     key=lambda i: cancelled[rows[i]['block_number']], default=None)
    drop = cancelled[rows[drop_index]['block_number']] if drop_index is not None else ZERO
    if rows.target_oid == 630098926681 and (*quantities, round(drop)) != (0, 834, 411, 870):
        raise GapError(f'Default chart callouts changed: pre-fill SOL {quantities}, cancel-ahead SOL {drop}')
    return quantities, drop_index, drop


def draw(out, symbol, side, price, rows):
    (lo, hi, measured), drop_index, drop = callouts(rows)
    plt = oxa.style()
    # Use the sibling's fallback for all text: both regular and bold are available.
    plt.rcParams['font.family'] = 'DejaVu Sans'
    x = [r['elapsed_ms'] / 1000 for r in rows]
    lower = [float(r['l2_scenario_lower']) for r in rows]
    upper = [float(r['l2_scenario_upper']) for r in rows]
    ahead = [float(r['l4_size_ahead']) for r in rows]
    slate = '#475569'
    joined = datetime.fromisoformat(rows[0]['timestamp'])
    heading = f'Queue ahead of one Hyperliquid {symbol} {"bid" if side == "B" else "ask"}'
    date = f'{joined:%b} {joined.day}, {joined.year}'
    qualifier = f'at {price}, {date}'
    title = f'{heading} {qualifier}'
    estimates = f'Just before the fill, the two depth-only estimates were {lo} and {hi} SOL.'
    actual_size = f'L4 shows {measured} SOL ahead.'
    footer = 'Data: 0xArchive REST API · Hyperliquid L4 book, diffs and trades · values at block closes'

    fig, ax = plt.subplots(figsize=(10, 6.5))
    headline = fig.text(0.035, 0.965, title, va='top', fontsize=18, fontweight='bold', color=oxa.INK)
    wrapped = headline.get_window_extent().x1 > fig.bbox.width * 0.965
    offset = 0.04 if wrapped else 0
    if wrapped:
        headline.set_text(f'{heading}\n{qualifier}')
    fig.subplots_adjust(left=0.14, right=0.96, bottom=0.223, top=0.575 - offset)
    fig.text(0.035, 0.908 - offset, f'{estimates}\n{actual_size}', va='top', fontsize=16, color=slate)
    fig.text(0.035, 0.033, footer, va='bottom', fontsize=14, color=slate)

    band = ax.fill_between(x, lower, upper, step='post', color='#fae6c7', linewidth=0,
                           zorder=1, label='Between the two depth-only estimates')
    behind, = ax.step(x, upper, where='post', color='#d97706', linewidth=2.2, linestyle='--',
                      label='Depth-only estimate, every cancel behind you')
    before, = ax.step(x, lower, where='post', color='#64748b', linewidth=1.85, linestyle=':',
                      dash_capstyle='round', zorder=3, label='Depth-only estimate, every cancel ahead of you')
    actual, = ax.step(x, ahead, where='post', color='#111111', linewidth=3.2, zorder=4,
                      label='Actual queue ahead (L4)')
    legend_style = dict(loc='upper left', fontsize=16, frameon=False, borderaxespad=0,
                        handlelength=1.5, handletextpad=0.5, labelspacing=0.35)
    fig.legend(handles=[actual, band], ncols=2, bbox_to_anchor=(0.035, 0.805 - offset), **legend_style)
    fig.legend(handles=[behind, before], bbox_to_anchor=(0.035, 0.728 - offset), **legend_style)

    if drop_index is not None:
        drop_midpoint = (ahead[drop_index - 1] + ahead[drop_index]) / 2
        ax.annotate(f'{round(drop)} SOL ahead left in one block', (x[drop_index], drop_midpoint),
                    xytext=(14, 6), textcoords='offset points', va='bottom', fontsize=15, color=slate,
                    arrowprops={'arrowstyle': '-', 'color': slate, 'linewidth': 0.8, 'shrinkB': 0})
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
                metadata={'Title': title, 'Description': f'{estimates} {actual_size} {footer}'})
    plt.close(fig)
