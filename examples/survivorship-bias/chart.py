"""Render only the aggregate daily portfolio paths."""
import csv
from datetime import date

import oxa


def draw(source, destination):
    plt = oxa.style()
    plt.rcParams['font.family'] = 'DejaVu Sans'
    import matplotlib.dates as mdates
    from matplotlib.ticker import StrMethodFormatter

    with source.open() as f:
        rows = list(csv.DictReader(f))
    days = [date.fromisoformat(row['holding_day_utc']) for row in rows]
    gap = [float(row['gap_pp']) for row in rows]
    removed = [int(row['point_in_time_n']) - int(row['survivors_n']) for row in rows]
    full, kept = (float(rows[-1][k]) for k in ('point_in_time_pct', 'survivors_pct'))
    dark, green, amber = '#202926', '#08744B', '#A34908'
    fig, (top, bottom) = plt.subplots(2, 1, figsize=(7, 8.5), sharex=True,
                                      gridspec_kw={'height_ratios': [2, 1]})
    fig.subplots_adjust(left=.13, right=.95, top=.745, bottom=.18, hspace=1.08)
    fig.text(.025, .96, f'Leaving out delisted perps changed\nthe return by {gap[-1]:.2f} points',
             color=dark, fontsize=18, weight='bold', va='top')
    fig.text(.025, .82, f'Point-in-time  {full:.2f}%     Survivors  {kept:.2f}%',
             color=dark, fontsize=16, weight='bold')
    top.set_title('Survivors minus point-in-time (pp)', color=dark, fontsize=17)
    top.tick_params(labelbottom=True)
    top.set_xlabel('Holding day (UTC)', color=dark, fontsize=17)
    top.axhline(0, color=dark, lw=1)
    top.fill_between(days, gap, 0, color=green, alpha=.12)
    top.plot(days, gap, color=green, lw=1.8)
    top.plot(days[-1], gap[-1], 'o', color=green, markersize=6)
    top.annotate(f'{gap[-1]:+.2f}', (days[-1], gap[-1]), xytext=(-2, 17),
                 textcoords='offset points', ha='right', color=green, fontsize=17, weight='bold')
    top.yaxis.set_major_formatter(StrMethodFormatter('{x:.1f}'))
    bottom.set_title('Markets left out each day', color=dark, fontsize=17)
    bottom.step(days, removed, where='post', color=amber, lw=2.5)
    bottom.fill_between(days, removed, step='post', color=amber, alpha=.10)
    bottom.set_yticks([0, 10, 20])
    bottom.set_ylim(-1, 22)
    bottom.xaxis.set_major_locator(mdates.MonthLocator(bymonth=[1, 4, 7, 10, 12]))
    bottom.xaxis.set_major_formatter(mdates.DateFormatter('%b'))
    for ax in (top, bottom):
        ax.margins(x=.025)
        ax.tick_params(length=0, pad=7, labelsize=17, colors=dark)
        ax.spines[['left', 'bottom']].set_visible(False)
    fig.text(.025, .027, f'Hyperliquid  /  {days[0]:%b %d} to {days[-1]:%b %d, %Y} UTC\nSource: 0xArchive',
             fontsize=17, color=dark)
    fig.savefig(destination, dpi=180, pad_inches=.16)
    plt.close(fig)
