"""Two static charts, drawn for a 390 px display width.

The figures are 3.9 in wide and saved at 200 dpi (780 px), so a phone shows them at
half size: essential text of 9 pt or more is 12 px or more on screen.
"""
from decimal import Decimal

import matplotlib.text
from matplotlib.patches import Patch
from matplotlib.ticker import FormatStrFormatter, MaxNLocator

import oxa

WIDTH_IN, DPI, PHONE_PX, MIN_DISPLAY_PX = 3.9, 200, 390, 12
FONT = 9
HALO = dict(fc='white', ec='none', pad=1.5)


def setup():
    plt = oxa.style()
    plt.rcParams.update({'font.size': FONT, 'axes.labelsize': FONT, 'axes.titlesize': FONT + 0.5,
                         'xtick.labelsize': FONT, 'ytick.labelsize': FONT, 'savefig.bbox': 'standard',
                         'savefig.dpi': DPI, 'axes.titlepad': 6})
    return plt


def money(value):
    """A Decimal as plain text without trailing zeros: 0 and 0.05335."""
    value = Decimal(value)
    return '0' if value == 0 else format(value.normalize(), 'f')


def fill_kind(filled, submitted):
    """zero, partial or full, from the filled and submitted quantities."""
    filled, submitted = Decimal(filled), Decimal(submitted)
    return 'zero' if filled == 0 else 'full' if filled == submitted else 'partial'


def check_readable(fig):
    """Raise if any visible text would show below 12 px at a 390 px display width."""
    shown = PHONE_PX / (WIDTH_IN * DPI)
    floor = MIN_DISPLAY_PX / (DPI / 72 * shown)
    small = [(t.get_text(), t.get_fontsize()) for t in fig.findobj(matplotlib.text.Text)
             if t.get_visible() and t.get_text().strip() and t.get_fontsize() < floor - 1e-9]
    if small:
        raise ValueError(f'text below {floor:.2f} pt: {small}')


def texts(case, s):
    """Strings that carry numbers, built from the replay results and the case."""
    before, size, after = (Decimal(case[k]) for k in ('before', 'size', 'after'))
    submitted = Decimal(s['submitted'])
    first, late = Decimal(s['filled']['normal_block']), Decimal(s['filled']['late_block'])
    balance = after - size
    return dict(
        figure=f"NautilusTrader {s['version']}, test order {money(submitted)} BTC,\narrival gap {s['delay_ms']['block']} ms",
        first=f'Trade first: {money(first)} BTC filled', late=f'Book update first: {money(late)} BTC filled',
        first_kind=fill_kind(first, submitted), late_kind=fill_kind(late, submitted),
        trade=f'trade\n{size:.5f} BTC', level=f'book\n\u2192 {after:.5f}',
        correct=f'correct queue\nahead: {after:.5f}', balance=balance,
        second=f'Trade subtracted again:\n{abs(balance):.5f} BTC past the queue')


def timeline(case, s, path):
    """Illustrative queue accounting for the two orders, with the simulator's fills in the titles."""
    plt = setup()
    t = texts(case, s)
    before, size, after = (Decimal(case[k]) for k in ('before', 'size', 'after'))
    trade, level = t['trade'], t['level']
    panels = [([('start', before), (trade, before - size), (level, after)], t['first'], t['first_kind']),
              ([('start', before), (level, after), (trade, after - size)], t['late'], t['late_kind'])]
    top_v, low_v, after_v = float(before), min(float(after - size), 0), float(after)
    pad = (top_v - low_v) * 0.18
    fig, axes = plt.subplots(2, 1, figsize=(WIDTH_IN, 6.9), sharey=True, layout='constrained')
    fig.suptitle(t['figure'], fontsize=FONT + 0.5, fontweight='bold', ha='left', x=0.01)
    fig.supylabel('Queue ahead, as computed in issue #6000 (BTC)', fontsize=FONT)
    for ax, (steps, title, kind) in zip(axes, panels):
        xs = list(range(len(steps)))
        ys = [float(v) for _, v in steps]
        ax.axhline(0, color=oxa.MUTED, linewidth=1.2)
        ax.axhline(after_v, color=oxa.GREEN, linewidth=1.8, linestyle=(0, (5, 3)))
        ax.annotate(t['correct'], (-0.75, after_v), textcoords='offset points', xytext=(0, 4),
                    ha='left', va='bottom', fontsize=FONT, color=oxa.GREEN, bbox=HALO, zorder=4)
        ax.step(xs, ys, where='post', color=oxa.INK, linewidth=2.2, zorder=3)
        for x, y in zip(xs, ys):
            below = y < 0
            ax.plot(x, y, 'o', color=oxa.RED if below else oxa.INK, markersize=7, zorder=5)
            ax.annotate(f'{y:,.5f}', (x, y), textcoords='offset points', xytext=(7, -16 if below else 6),
                        ha='left', fontsize=FONT, color=oxa.RED if below else oxa.INK, bbox=HALO, zorder=6)
            if below and kind != 'zero':
                ax.annotate(t['second'], (x, y), textcoords='offset points', xytext=(-10, 0), ha='right',
                            va='center', fontsize=FONT, color=oxa.RED, bbox=HALO, zorder=6)
        ax.set_title(title, loc='left', fontweight='bold', color=oxa.RED if kind != 'zero' else oxa.GREEN)
        ax.set_xlim(-0.8, 2.8)
        ax.set_xticks(xs)
        ax.set_xticklabels([label for label, _ in steps])
        ax.set_ylim(low_v - pad, top_v + pad)
        ax.yaxis.set_major_formatter(FormatStrFormatter('%.2f'))
    check_readable(fig)
    fig.savefig(path)
    plt.close(fig)


def bars(s, path):
    """Filled quantity per version and arrival sequence, one bar each."""
    plt = setup()
    keys = ['normal_1ms', 'late_1ms', 'normal_block', 'late_block', 'same_arrival_time_trade_first']
    a, b = s['delay_ms']['1ms'], s['delay_ms']['block']
    labels = {'normal_1ms': f'Trade first, {a} ms gap', 'late_1ms': f'Book first, {a} ms gap',
              'normal_block': f'Trade first, {b} ms gap', 'late_block': f'Book first, {b} ms gap',
              'same_arrival_time_trade_first': 'Same arrival time, trade first'}
    groups = [(s['version'], s['filled'])]
    if s.get('control_filled'):
        groups.append((s['control_version'], s['control_filled']))
    n = sum(len(keys) + 1 for _ in groups)
    top = max(float(Decimal(v)) for _, g in groups for v in g.values()) or 1e-5
    fig, ax = plt.subplots(figsize=(WIDTH_IN, 1.2 + 0.36 * n), layout='constrained')
    y, ticks, names = n - 1, [], []
    for title, g in groups:
        ax.text(0, y, title, fontsize=FONT, fontweight='bold', va='center', ha='left', color=oxa.INK)
        y -= 1
        for k in keys:
            v = Decimal(g[k])
            hit = fill_kind(v, s['submitted']) != 'zero'
            ax.barh(y, float(v), height=0.62, color=oxa.RED if hit else oxa.GREEN)
            ax.text(float(v), y, f' {money(v)}', va='center', fontsize=FONT, color=oxa.RED if hit else oxa.INK)
            ticks.append(y)
            names.append(labels[k])
            y -= 1
    ax.set_yticks(ticks)
    ax.set_yticklabels(names)
    ax.set_ylim(-0.7, n - 0.4)
    ax.set_xlim(0, top * 1.9)
    ax.xaxis.set_major_locator(MaxNLocator(3))
    ax.xaxis.set_major_formatter(FormatStrFormatter('%.2f'))
    ax.set_xlabel('Filled (BTC)')
    ax.grid(axis='y', visible=False)
    ax.legend(handles=[Patch(color=oxa.RED, label='false fill')], loc='upper right', fontsize=FONT)
    ax.set_title(f"Test order: {money(s['submitted'])} BTC", loc='left', color=oxa.MUTED)
    fig.suptitle('Simulated fill by arrival order', fontsize=FONT + 1, fontweight='bold', ha='left', x=0.01)
    check_readable(fig)
    fig.savefig(path)
    plt.close(fig)
