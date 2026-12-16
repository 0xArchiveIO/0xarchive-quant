"""Toy 1h EMA strategy, not an execution model or trading advice.

python backtest_jesse.py         # after jesse_csv.py and native_limit.py
python backtest_jesse.py --full  # after the multi-month export
"""
import argparse
import json
from datetime import datetime, timezone
from tempfile import TemporaryDirectory
from pathlib import Path

import numpy as np
from jesse import helpers
from jesse.research import backtest
from jesse.strategies import Strategy

import oxa
from jesse_csv import COLUMNS, DATA, EXCHANGE, check_jesse, load_run, write_json


class ToyTrend(Strategy):
    """Seed both EMAs at the first hourly close; wait for 200 bars."""

    def before(self):
        if self.index == 0:
            self.fast = self.slow = self.price
        else:
            self.fast += (self.price - self.fast) * 2 / 51
            self.slow += (self.price - self.slow) * 2 / 201

    def should_long(self):
        return self.index >= 199 and self.fast > self.slow

    def should_short(self):
        return self.index >= 199 and self.fast < self.slow

    def go_long(self):
        self.buy = 0.5 * self.balance / self.price, self.price

    def go_short(self):
        self.sell = 0.5 * self.balance / self.price, self.price

    def update_position(self):
        if (self.is_long and self.should_short()) or (self.is_short and self.should_long()):
            self.liquidate()


def simulate(summary, source):
    check_jesse()
    with source.open(encoding="utf-8") as stream:
        if stream.readline().strip() != ",".join(COLUMNS):
            raise ValueError("Wrong Jesse column order")
        candles = np.loadtxt(stream, delimiter=",", ndmin=2)
    if candles.shape != (summary["rows"], 6):
        raise ValueError("Unexpected candle array shape")
    symbol = summary["symbol"]
    config = dict(exchange=EXCHANGE, starting_balance=10_000, fee=0.00045,
                  type="futures", simulation_model="perpetual_futures", annualization=365,
                  futures_leverage=1, futures_leverage_mode="cross", warm_up_candles=0)
    route = dict(exchange=EXCHANGE, symbol=symbol, timeframe="1h", strategy=ToyTrend)
    series = dict(exchange=EXCHANGE, symbol=symbol, candles=candles)
    result = backtest(config, [route], [], {helpers.key(EXCHANGE, symbol): series},
                      generate_equity_curve=True, fast_mode=True)
    fields = ("total", "net_profit", "net_profit_percentage", "max_drawdown", "win_rate", "fee")
    metrics = {k: result["metrics"].get(k) for k in fields}
    if not result["equity_curve"]:
        raise ValueError("No Jesse equity curve. Try a longer window.")
    curve = result["equity_curve"][0]["data"]
    summary["backtest"] = dict(
        strategy="1h EMA 50/200, long/short from bar 200, half balance per entry",
        config=config, metrics=metrics, first_candle=oxa.iso(candles[0, 0]),
        last_candle=oxa.iso(candles[-1, 0]), equity_points=len(curve),
        first_equity=curve[0]["value"], last_equity=curve[-1]["value"],
    )
    return curve


def heading_font(plt, stage):
    """Agg otherwise renders variable-only Geist at regular weight for bold."""
    from fontTools.ttLib import TTFont
    from fontTools.varLib.instancer import instantiateVariableFont
    from matplotlib import font_manager as fm

    family = plt.rcParams["font.family"][0]
    with TTFont(str(fm.findfont(fm.FontProperties(family=family)))) as regular:
        if "fvar" in regular and any(a.axisTag == "wght" for a in regular["fvar"].axes):
            target = stage / "bold.ttf"
            instantiateVariableFont(regular, {"wght": 700}, inplace=True, updateFontNames=True).save(target)
            return fm.FontProperties(fname=target, size=21)
    return fm.FontProperties(family=family, weight="bold", size=21)


def day(ms):
    return datetime.fromtimestamp(ms/1000, timezone.utc)


def draw(summary, curve, target, full):
    from matplotlib import dates, ticker

    plt = oxa.style()
    plt.rcParams.update({"savefig.bbox": None, "text.parse_math": False})
    title = heading_font(plt, target.parent)
    fig = plt.figure(figsize=(7, 5.4) if full else (7.3, 9.2), dpi=160)
    start, end = summary["start_ms"], summary["end_exclusive_ms"]
    coin = summary["coin"]

    def label(y, text, x=.05, heading=False, **options):
        style = dict(fontproperties=title) if heading else dict(fontsize=16)
        fig.text(x, y, text, va="center", color=oxa.INK, **style, **options)

    if full:
        label(.92, f"{coin} backtest: Jesse equity (USD)", heading=True)
        label(.82, f"{summary['rows']:,} one-minute candles   ·   {summary['missing_minutes']:,} missing minutes")
        ax = fig.add_axes([.205, .255, .71, .49])
        ax.set_xlim(day(start), day(end))
    else:
        native = summary["native"]
        # The last timestamp is the open of the final one-minute candle.
        first, stop = native["earliest_ms"], native["latest_ms"] + 60_000
        api_days = f"{round((stop-first)/oxa.DAY_MS, 1):g} days"
        csv_days = f"{round((end-start)/oxa.DAY_MS, 1):g} days"
        label(.935, f"Hyperliquid’s API: last {api_days}.\nThis CSV: {csv_days}.", heading=True)

        # Keep the native tail after midnight on the same clock as equity.
        # Bars represent elapsed time, not the fraction of minutes present.
        spans = fig.add_axes([.18, .675, .76, .16])
        ax = fig.add_axes([.18, .265, .76, .255], sharex=spans)
        ax.set_xlim(day(min(start, first)), day(max(end, stop)))
        spans.set_ylim(-.5, 1.5)
        spans.set_yticks([1, 0], ["API", "CSV"])
        spans.tick_params(labelsize=16, colors="#474747", length=0, pad=8)
        spans.grid(False)
        spans.spines[["left", "bottom"]].set_visible(False)
        spans.barh(1, day(stop)-day(first), left=day(first), height=.72, color=oxa.AMBER)
        spans.annotate(f"Last {api_days} · {native['count']:,} candles", (day(first), 1),
                       xytext=(-12, 0), textcoords="offset points", ha="right", va="center",
                       color=oxa.INK, fontsize=16)
        spans.barh(0, day(end)-day(start), left=day(start), height=.72, color="#D6F5E0")
        spans.barh(-.32, day(end)-day(start), left=day(start), height=.08, color=oxa.GREEN)
        spans.text(day((start+end)/2), .04,
                   f"{csv_days} · {summary['rows']:,} candles · {summary['missing_minutes']:,} missing minutes",
                   ha="center", va="center", color=oxa.INK, fontsize=16)
        label(.565, "Jesse equity, toy 1h EMA 50/200 (USD)", heading=True)

    ax.plot([datetime.fromtimestamp(p["time"], timezone.utc) for p in curve],
            [p["value"] for p in curve], color=oxa.INK, linewidth=1.9 if full else 2.3)
    lo, hi = ax.get_ylim()
    ticks = ticker.MaxNLocator(4, integer=True).tick_values(lo, hi)
    ax.set_yticks([t for t in ticks if lo <= t <= hi])
    oxa.thousands(ax, prefix="$")
    if full:
        middle = day((start+end)/2).replace(day=1, hour=0, minute=0)
        ax.set_xticks([day(start), middle, day(end)])
    else:
        ax.set_xticks([day(start + round(i*(end-start)/3/oxa.DAY_MS)*oxa.DAY_MS) for i in range(4)])
    ax.xaxis.set_major_formatter(dates.DateFormatter("%b ’%y" if full else "%b %d", tz=timezone.utc))
    ax.tick_params(labelsize=16, colors="#474747", length=0, pad=8)
    ax.spines["left"].set_visible(False)
    if full:
        label(.114, "Toy 1h EMA 50/200   ·   0.045% fee per side")
        label(.048, "Sources: 0xArchive, Jesse   ·   UTC")
    else:
        years = str(day(start).year)
        last_year = day(summary["native"]["latest_ms"]).year
        if last_year != day(start).year:
            years += f"–{last_year}"
        label(.165, f"{coin}   ·   {years} (UTC)   ·   0.045% fee per side")
        if "archive_floor" in summary:
            floor = summary["archive_floor"]["utc"]
            label(.10, f"0xArchive one-minute candles start\n{floor}; Free keys read the last 30 days.")
        label(.032, "Sources: 0xArchive, Hyperliquid, Jesse")
    fig.savefig(target)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true", help="Use the long export without a native comparison")
    args = parser.parse_args()
    path, summary, source = load_run(args.full)
    if not args.full and "native" not in summary:
        parser.error("Run native_limit.py for the current CSV first.")
    curve = simulate(summary, source)
    name = "backtest_full.png" if args.full else "backtest_window.png"
    with TemporaryDirectory(dir=DATA) as tmp:
        stage = Path(tmp)
        draw(summary, curve, stage / name, args.full)
        write_json(stage / "equity.json", [{"time": p["time"], "value": p["value"]} for p in curve])
        write_json(stage / path.name, summary)
        (stage / "equity.json").replace(DATA / name.replace(".png", ".json"))
        (stage / name).replace(DATA / name)
        (stage / path.name).replace(path)
    print(json.dumps(summary["backtest"], indent=2))


if __name__ == "__main__":
    main()
