"""Two charts: how far off each estimator is, and where the error comes from."""
import oxa

LABELS = {'size_match_power_2': 'Size match, else power 2', 'power_2': 'Power 2', 'power_3': 'Power 3',
          'power_2_jump': 'Power 2, 400 ms correction', 'proportional': 'Proportional', 'size_match': 'Size match only',
          'log': 'Log', 'cancels_behind': 'Every cancel behind you', 'cancels_ahead': 'Every cancel ahead of you'}


def bars(plt, rows, windows, view, colors, title, note, path):
    fig, ax = plt.subplots(figsize=(8, 0.55 * len(rows) + 1.7))
    right = max(max(w['error'][view][n]['mean'] for w in windows) for n, _, _ in rows) * 100 + 3
    for i, (name, label, mean) in enumerate(rows):
        ax.barh(i, mean * 100, height=0.62, color=colors[i])
        dots = [w['error'][view][name]['mean'] * 100 for w in windows]
        if len(dots) > 1:
            ax.plot(dots, [i + (k % 5 - 2) * 0.09 for k in range(len(dots))], 'o', ms=4.6, color=oxa.INK, mec='white', mew=0.8, clip_on=False, zorder=3)
        ax.text(right, i, f'{mean:.1%}', va='center', ha='right', fontsize=13, fontweight='bold', color=oxa.INK)
    ax.set_yticks(range(len(rows)), [label for _, label, _ in rows])
    ax.tick_params(axis='y', labelsize=12, labelcolor=oxa.INK, length=0)
    ax.invert_yaxis()
    ax.set_xlim(0, right)
    ax.grid(axis='y', visible=False)
    ax.grid(axis='x', color=oxa.GRID)
    ax.set_axisbelow(True)
    ax.set_xlabel('Average error, % of the other orders’ size at that price (lower is better)')
    fig.suptitle(title, x=0.0, ha='left', fontsize=15, fontweight='bold')
    oxa.source_note(fig, note)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def draw(total, windows, out):
    plt = oxa.style()
    several = len(windows) > 1
    where = f'{len(windows)} ten-minute windows, December 10 to 21, 2026 UTC.\nBars: average of the window means. Dots: one window each.' if several \
        else f"{windows[0]['symbol']}, {windows[0]['minutes']} minutes from {windows[0]['start']}."
    source = f'Hyperliquid {"BTC, ETH and SOL, " if several else ""}{where} Source: 0xArchive L4 and trade data.'
    block = total['error']['block']
    rows = sorted(((n, LABELS[n], block[n]['mean']) for n in block), key=lambda r: r[2])
    bars(plt, rows, windows, 'block', [oxa.GREEN if n == 'size_match_power_2' else oxa.AMBER if n == 'size_match' else '#9CA3AF' for n, _, _ in rows],
         'Queue-position error with book totals once per block', source, out / 'error_by_estimator.png')
    order = total['error']['order']
    rows = [(n, label, order[n]['mean']) for n, label in (
        ('power_2', 'Power 2'), ('size_match_power_2', 'Size match, else power 2'), ('true_adds', 'Power 2, told where adds landed'),
        ('true_cancels', 'Told where cancels were'), ('true_cancels_and_adds', 'Told both'))]
    bars(plt, rows, windows, 'order', ['#9CA3AF', oxa.GREEN, oxa.AMBER, oxa.AMBER, oxa.AMBER],
         'Queue-position error when told where changes landed', source, out / 'error_sources.png')
