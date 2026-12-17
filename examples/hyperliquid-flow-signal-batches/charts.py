"""Aggregate comparisons only. No trade-level path or individual notionals."""
from datetime import datetime, timedelta
from decimal import Decimal

import oxa

ACCENT = '#08774B'
DARK = '#33383B'


def usd(value):
    """Lossless labels for thresholds entered as whole dollars."""
    sign = '−' if value < 0 else ''
    amount = abs(value)
    if amount and amount % 1_000_000 == 0:
        return f'{sign}${amount // 1_000_000:,}M'
    return f'{sign}${amount:,}'


def point_label(value, threshold):
    """Round for reading unless rounding would obscure the threshold comparison."""
    amount = abs(Decimal(value))
    digits = 0
    while (amount != threshold and round(amount, digits) == threshold or
           amount and round(amount, digits) == 0):
        digits += 1
    return ('−' if Decimal(value) < 0 else '') + f'${amount:,.{digits}f}'


def tick_label(value, spacing):
    scale, suffix = (1_000_000, 'M') if abs(spacing) >= 10_000 else (1, '')
    step = Decimal(str(abs(spacing))) / scale
    digits = max(0, -int(step.normalize().as_tuple().exponent))
    return ('−' if value < 0 else '') + f'${abs(value)/scale:,.{digits}f}{suffix}'


def signals(plt, s):
    rows = s['thresholds']
    n, repeats = len(rows), s['shuffles']
    first = datetime.fromisoformat(s['start']).date()
    last = datetime.fromisoformat(s['end_exclusive']).date() - timedelta(days=1)
    dates = f'{first:%b} {first.day}, {first.year}' if first == last else f'{first} to {last}'
    grouped = {r['shuffle']['grouped_changed_time_or_side'] for r in rows}
    if len(grouped) != 1 or not all(r['shuffle']['identical_block_events'] for r in rows):
        raise ValueError('Grouped signals changed')
    # Horizontal bars give neighboring whole-dollar thresholds distinct labels.
    panel = max(1.8, .49 * n)
    height = 5.9 + 2 * panel
    fig = plt.figure(figsize=(6.5, height), dpi=180)

    def text(y, label, size=16, bold=False, color=DARK):
        fig.text(.045, 1 - y / height, label, va='top', fontsize=size, color=color,
                 weight='bold' if bold else 'normal', linespacing=1.18)

    text(.18, 'Checking after every trade\nvs once per timestamp', 21, True, oxa.INK)
    text(1.01, f"Hyperliquid {s['symbol']}, {dates} UTC.\n60 s net taker flow; grouped = all trades\nsharing one execution millisecond.")
    text(2.26, 'Per-trade signals with no same-side\ngrouped signal', 17, True, oxa.INK)
    text(3.00, 'Threshold     Count (% of per-trade signals)', 15)
    text(3.68 + panel, f'Shuffles that changed the signal\nsequence (of {repeats:,})', 17, True, oxa.INK)
    text(height - 1.04, f'Grouped: {grouped.pop():,} of {repeats:,} at every threshold', 16, True)
    text(height - .46, f"0xArchive · Hyperliquid {s['symbol']} trades", 15)
    ticks = [usd(r['threshold']) for r in rows]
    left = max(.15, .028 * max(map(len, ticks)) + .055)
    for top, is_rate in [(3.4, True), (4.46 + panel, False)]:
        ax = fig.add_axes([left, 1 - (top + panel) / height, .96 - left, panel / height])
        values = [r['unmatched_per_fill'] if is_rate else r['shuffle']['changed_time_or_side']
                  for r in rows]
        ax.barh(range(n), values, height=.56, color=ACCENT)
        ax.set_yticks(range(n), ticks)
        ax.set_ylim(n - .5, -.5)
        ax.set_xlim(0, max(1, max(values)) * (1.70 if is_rate else 1.32))
        ax.tick_params(length=0, pad=9, labelsize=16, colors=DARK)
        ax.xaxis.set_visible(False)
        ax.spines['bottom'].set_visible(False)
        ax.grid(False)
        for i, (value, row) in enumerate(zip(values, rows)):
            label = f'{value:,}'
            if is_rate:
                pct = row['unmatched_pct']
                label += f' ({pct:.1f}%)' if pct is not None else ' (n/a)'
            ax.annotate(label, (value, i), xytext=(6, 0), textcoords='offset points',
                        va='center', fontsize=16, weight='bold', color=ACCENT)
    return fig


def example(plt, s):
    from matplotlib.ticker import MaxNLocator

    e = s['example']
    threshold = e['threshold']
    level = threshold if e['side'] == 'BUY' else -threshold
    values = [Decimal(e[k]) for k in ('net_after_expiry', 'net_at_trigger', 'net_at_close')]
    points = list(map(float, values))
    fig = plt.figure(figsize=(6.5, 8.0), dpi=180)
    fig.text(.045, .945, 'One timestamp group,\ntwo answers', va='top', fontsize=21,
             weight='bold', color=oxa.INK)
    # Label the dashed line outside the axes: a near-threshold observation
    # can sit on either side of it, especially for SELL examples.
    fig.text(.045, .818, f'Dashed line: {usd(level)} threshold', fontsize=16, color='#914900')
    left = .25 if level < 0 else .22
    ax = fig.add_axes([left, .225, .93 - left, .54])
    ax.set_ylabel('60 s net taker flow (USD)', fontsize=16, labelpad=9)
    low, high = min(points + [level]), max(points + [level])
    span = max(high - low, 1e-9)
    ax.set_ylim(low - span * (.80 if level < 0 else .48), high + span * .80)
    ax.set_xlim(-.55, 2.55)
    ax.set_xticks(range(3), ['Before this\ngroup', f"After {e['index']:,} of\n{e['trades']:,} trades",
                            f"After all\n{e['trades']:,} trades"])
    ax.tick_params(length=0, pad=9, labelsize=16, colors=DARK)
    ax.yaxis.set_major_locator(MaxNLocator(nbins=5, steps=[1, 2, 5, 10]))
    ticks = ax.get_yticks()
    spacing = float(f'{ticks[1] - ticks[0]:.8g}')
    ax.yaxis.set_major_formatter(lambda v, _: tick_label(v, spacing))
    ax.axhline(level, color=oxa.AMBER, linestyle='--', lw=2)
    ax.scatter(range(3), points, c=[DARK, ACCENT, DARK], s=115, zorder=5)
    for i, value in enumerate(values):
        above = i == 1 if level > 0 else i != 1
        label = point_label(value, threshold)
        if i == 1:
            label = f"per-trade check:\n{e['side']}\n{label}" if above else f"{label}\nper-trade check:\n{e['side']}"
        if i == 2:
            label += f"\ngrouped check:\n{e['block_side'] or 'no signal'}"
        ax.annotate(label, (i, points[i]), xytext=(0, 12 if above else -12),
                    textcoords='offset points', va='bottom' if above else 'top', ha='center',
                    fontsize=16, weight='bold', color=ACCENT if i == 1 else DARK, linespacing=1.22)
    stamp = e['time'][:23].replace('T', ' ')
    fig.text(.045, .045, f"0xArchive · Hyperliquid {s['symbol']} trades\n{stamp} UTC", fontsize=15, color=DARK)
    return fig


def draw(summary, output):
    plt = oxa.style()
    with plt.rc_context({'savefig.bbox': None, 'text.parse_math': False}):
        fig = signals(plt, summary)
        fig.savefig(output / 'signals_vs_blocks.png', dpi=180)
        plt.close(fig)
        if summary['example'] is not None:
            fig = example(plt, summary)
            fig.savefig(output / 'example_block.png', dpi=180)
            plt.close(fig)
