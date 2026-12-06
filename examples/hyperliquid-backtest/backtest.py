"""Compare mid-price fills with a book walk and fees on Hyperliquid BTC perps.

    python backtest.py
    python backtest.py --days 7 --notional-usd 100000
    python backtest.py --fee-bps 4 --max-book-requests 100
    python backtest.py --days 5

A toy strategy for testing execution models on simulated fills against
stored L2 snapshots. Set OXARCHIVE_API_KEY first.
"""
import argparse
from collections import Counter
from dataclasses import dataclass
import json
import math
from pathlib import Path
import time

import numpy as np
import pandas as pd

import oxa

MINUTE = pd.Timedelta(minutes=1)
MINUTE_MS = 60_000
SIZES = [10_000, 25_000, 50_000, 100_000, 250_000, 500_000, 1_000_000, 2_500_000, 5_000_000]
MODELS = {"mid": ("Mid-price fills", oxa.INK), "walk": ("Book walk", oxa.AMBER),
          "net": ("Book walk + fees", oxa.GREEN)}
COSTS = {"spread": "Half-spread", "slippage": "Depth slippage", "fee": "Taker fee"}


@dataclass(frozen=True)
class Book:
    timestamp: pd.Timestamp
    bids: tuple
    asks: tuple
    source: str

    @property
    def mid(self):
        return (self.bids[0][0] + self.asks[0][0]) / 2

    def levels(self, side):
        return self.asks if side == 1 else self.bids


def candle_closes(client, start, end):
    rows = client.pages("/v1/hyperliquid/candles/BTC",
                        {"start": start, "end": end - 1, "limit": 10_000, "interval": "1m"}, kind="candles")
    frame = pd.DataFrame.from_records(rows, columns=["timestamp", "close"])
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True, format="ISO8601")
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce")  # null or non-numeric -> NaN
    starts = pd.date_range(pd.to_datetime(start, unit="ms", utc=True),
                           pd.to_datetime(end, unit="ms", utc=True), freq="min", inclusive="left")
    on_grid = frame[frame["timestamp"].isin(starts)]
    repeated = on_grid[on_grid.duplicated("timestamp", keep=False)]
    conflicting = repeated.groupby("timestamp")["close"].nunique(dropna=False) > 1
    if conflicting.any():
        raise SystemExit(f"Conflicting duplicate BTC candles in {int(conflicting.sum())} minute(s), first "
                         f"{conflicting[conflicting].index[0]:%Y-%m-%d %H:%M} UTC; stopping rather than "
                         "choosing one close.")
    returned = on_grid.drop_duplicates("timestamp").set_index("timestamp")["close"]
    closes = returned.reindex(starts)
    present = starts.isin(returned.index)  # absence is decided by timestamp, before any close check
    usable = np.isfinite(closes) & (closes > 0)
    counts = {
        "rows_returned": len(frame), "rows_off_minute_grid": len(frame) - len(on_grid),
        "duplicate_rows": int(on_grid.duplicated("timestamp").sum()),
        "minutes_absent": int((~present).sum()),
        "minutes_with_null_or_non_numeric_close": int((present & closes.isna()).sum()),
        "minutes_with_nonfinite_or_nonpositive_close": int((present & closes.notna() & ~usable).sum()),
    }
    closes = closes.where(usable)
    closes.index += MINUTE  # Index by candle close, when it becomes observable.
    return closes, counts


def momentum_targets(closes):
    """Replace this function with a causal Series of 0 (flat) / 1 (long) targets.

    Index by decision minute. At each UTC hour, compare the just-closed 1m
    candle with the 1m close one hour earlier. Missing inputs mean no signal.
    """
    past = closes.shift(60)
    valid = closes.notna() & past.notna() & (closes.index.minute == 0)
    return (closes[valid] > past[valid]).astype(int)


def book_at(client, decision):
    start = int(decision.timestamp() * 1_000)
    rows = client.get("/v1/hyperliquid/orderbook/BTC/history",
                      {"start": start, "end": start + MINUTE_MS - 1, "limit": 1, "depth": 20}, kind="rows")["data"]
    if not rows:
        return None, "missing_book"
    if len(rows) != 1:
        return None, "invalid_book"
    row = rows[0]
    try:
        stamp = pd.Timestamp(row["timestamp"])
    except (KeyError, ValueError, TypeError):
        return None, "invalid_book"
    if stamp.tzinfo is None or not decision <= stamp < decision + MINUTE:
        return None, "outside_minute"

    def parse_levels(key, reverse):
        levels = tuple((float(level["px"]), float(level["sz"])) for level in row[key])
        if not 1 <= len(levels) <= 20 or any(not math.isfinite(p) or p <= 0 or not math.isfinite(q) or q <= 0
                                              for p, q in levels):
            raise ValueError("invalid level")
        prices = [p for p, _ in levels]
        if prices != sorted(set(prices), reverse=reverse):
            raise ValueError("misordered or duplicate levels")
        return levels

    try:
        bids, asks = parse_levels("bids", reverse=True), parse_levels("asks", reverse=False)
        if bids[0][0] >= asks[0][0]:
            return None, "invalid_book"
    except (KeyError, ValueError, TypeError):
        return None, "invalid_book"
    return Book(stamp, bids, asks, row.get("source", "unspecified")), None


def walk_book(levels, base_qty):
    """Return VWAP for a full fill, or None when visible depth runs out."""
    remainder, matched_usd = base_qty, 0.0
    for price, size in levels:
        consumed = min(remainder, size)
        matched_usd += price * consumed
        remainder -= consumed
        if remainder <= base_qty * 1e-12:
            return matched_usd / (base_qty - remainder)
    return None


def model_fill(book, decision, side, qty, fee_bps):
    levels = book.levels(side)
    vwap = walk_book(levels, qty)
    if vwap is None:
        return None
    mid = book.mid
    best = levels[0][0]
    fee_usd = qty * vwap * fee_bps / 10_000
    return {
        "mark_time": decision + MINUTE,
        "signed_qty": side * qty,
        "mid": mid,
        "vwap": vwap,
        "spread_bps": 10_000 * side * (best - mid) / mid,
        "slippage_bps": 10_000 * max(0.0, side * (vwap - best)) / mid,
        "fee_bps": 10_000 * fee_usd / (qty * mid),
        "fee_usd": fee_usd,
    }


def simulate(client, closes, targets, notional_usd, fee_bps, max_books):
    """Keep the same accepted orders and marks for all three cost models."""
    if (not targets.index.is_monotonic_increasing or not targets.index.is_unique
            or not targets.index.isin(closes.index).all() or not targets.isin([0, 1]).all()):
        raise ValueError("Strategy must return unique, ascending candle-close minutes with 0/1 targets")
    skips = Counter({reason: 0 for reason in ("missing_book", "outside_minute", "invalid_book", "insufficient_depth")})
    fills, books, lags_ms = [], [], []
    attempts, qty, sim_end, cap_hit = 0, 0.0, closes.index[-1], False
    for decision, target in targets.items():
        if decision + MINUTE > sim_end or target == int(qty > 0):
            continue
        if attempts == max_books:
            sim_end, cap_hit = decision, True
            break
        attempts += 1
        book, reason = book_at(client, decision)
        if book is None:
            skips[reason] += 1
            continue
        books.append(book)
        lags_ms.append((book.timestamp - decision) / pd.Timedelta(milliseconds=1))
        side = 1 if target else -1
        order_qty = notional_usd / book.mid if side == 1 else qty
        fill = model_fill(book, decision, side, order_qty, fee_bps)
        if fill is None:
            skips["insufficient_depth"] += 1
            continue
        fills.append(fill)
        qty = order_qty if target else 0.0
    return fills, books, lags_ms, attempts, skips, sim_end, cap_hit


def marked_pnl(closes, fills):
    """Cash P&L plus the open position at each close. Flat minutes need no price."""
    changes = pd.DataFrame(0.0, index=closes.index, columns=["qty", "mid", "walk", "net"])
    for fill in fills:
        qty = fill["signed_qty"]
        mid_cash = -qty * fill["mid"]
        walk_cash = -qty * fill["vwap"]
        changes.loc[fill["mark_time"]] = qty, mid_cash, walk_cash, walk_cash - fill["fee_usd"]
    running = changes.cumsum()
    held = running["qty"].abs() > 1e-12
    marks = (running["qty"] * closes).where(held, 0.0)
    return running[list(MODELS)].add(marks, axis=0)


def terminal_pnl(pnl):
    """P&L at the simulation end, or at the last valid mark if the end has none."""
    valid = pnl.dropna()
    return valid.iloc[-1], valid.index[-1], bool(pnl.iloc[-1].notna().all())


def depth_curve(books):
    indices = np.linspace(0, len(books) - 1, num=min(8, len(books))).round().astype(int) if books else []
    sample = [books[i] for i in indices]
    points = []
    for size in SIZES:
        point = {"notional_usd": size}
        for side, name in ((1, "buy"), (-1, "sell")):
            values = []
            for book in sample:
                levels = book.levels(side)
                vwap = walk_book(levels, size / book.mid)
                if vwap is not None:
                    values.append(10_000 * max(0.0, side * (vwap - levels[0][0])) / book.mid)
            point[name] = {"full_fills": len(values), "median_slippage_bps": float(np.median(values)) if values else None}
        points.append(point)
    return [book.timestamp.isoformat() for book in sample], points


def draw_charts(out, pnl, terminal, fills, depth, sample_count, start, end, notional_usd, fee_bps):
    plt = oxa.style()
    from matplotlib.ticker import FuncFormatter

    period = f"{start:%b %d} to {end:%b %d, %Y} UTC"
    source = "Data: 0xArchive REST API"
    fig, ax = plt.subplots(figsize=(10, 4.8))
    ax.axhline(0, color=oxa.GRID, linewidth=1)
    for name, (label, color) in MODELS.items():
        ax.plot(pnl.index, pnl[name], color=color, linewidth=1.25 if name == "net" else 1,
                linestyle="--" if name == "walk" else "-", label=f"{label}: {terminal[name]:+,.0f} USD")
    ax.set_title(f"Hyperliquid BTC toy backtest, simulated L2 fills | {period}", fontsize=14)
    ax.set_ylabel("Cumulative marked P&L (USD)")
    ax.legend(loc="best", fontsize=10)
    oxa.thousands(ax)
    oxa.date_axis(ax)
    ax.set_xlim(start, end)
    fig.tight_layout()
    oxa.source_note(fig, f"{source}  ·  ${notional_usd:,.0f} entry target  ·  {fee_bps:g} bps fee  ·  Same simulated orders and marks")
    fig.savefig(out / "execution_equity.png")
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(10, 4.6))
    if fills:
        data = [[f[f"{name}_bps"] for f in fills] for name in COSTS]
        boxes = ax.boxplot(data, patch_artist=True, widths=0.38,
                           medianprops={"color": oxa.INK, "linewidth": 1.5})
        for patch, color in zip(boxes["boxes"], (oxa.MUTED, oxa.AMBER, oxa.GREEN)):
            patch.set_facecolor(color)
            patch.set_alpha(0.65)
        for dot in boxes["fliers"]:
            dot.set(marker="o", markersize=3.5, markeredgecolor=oxa.MUTED, alpha=0.6)
        ax.set_xticks([1, 2, 3], list(COSTS.values()))
    else:
        ax.text(0.5, 0.5, "No orders filled under the model", ha="center", transform=ax.transAxes)
        ax.set_xticks([])
    ax.set_title(f"Hyperliquid BTC cost per fill | {period}")
    ax.set_ylabel("Cost vs contemporaneous mid (bps)")
    fig.tight_layout()
    oxa.source_note(fig, f"{source}  ·  {len(fills):,} simulated fills  ·  Box: middle 50%  ·  Dots: outliers")
    fig.savefig(out / "trade_cost_bps.png")
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(10, 4.8))
    sizes = [row["notional_usd"] for row in depth]
    for side, color, marker in (("buy", oxa.GREEN, "o"), ("sell", oxa.AMBER, "s")):
        median = [np.nan if row[side]["median_slippage_bps"] is None else row[side]["median_slippage_bps"] for row in depth]
        ax.plot(sizes, median, color=color, marker=marker, linewidth=1.5, label=side.capitalize(),
                linestyle="-" if side == "buy" else "--", markersize=7 if side == "buy" else 4,
                markerfacecolor=color if side == "buy" else "white")
        for size, y, row in zip(sizes, median, depth):
            count = row[side]["full_fills"]
            other = row["sell" if side == "buy" else "buy"]["median_slippage_bps"]
            above = other is None or y > other or (y == other and side == "buy")
            if 0 < count < sample_count:
                ax.annotate(f"{count}/{sample_count}", (size, y), textcoords="offset points",
                            xytext=(0, 9 if above else -15), ha="center", color=color, fontsize=9)
    ax.set_xscale("log")
    ax.set_xticks([1e4, 5e4, 1e5, 5e5, 1e6, 5e6])
    ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: f"${v / 1e6:g}M" if v >= 1e6 else f"${v / 1e3:g}k"))
    ax.set_title(f"Hyperliquid BTC depth slippage by order size | {period}", fontsize=14)
    ax.set_xlabel("Order notional at mid (USD, log scale)")
    ax.set_ylabel("Median slippage beyond best quote (bps)")
    ax.legend(loc="best", fontsize=10)
    ax.margins(y=0.18)
    if not sample_count:
        ax.text(0.5, 0.5, "No usable books", ha="center", transform=ax.transAxes)
    fig.tight_layout()
    oxa.source_note(fig, f"{source}  ·  {sample_count} books at evenly spaced indices among usable lookups  ·  Median among full fills  ·  Labels: fills out of {sample_count}")
    fig.savefig(out / "slippage_vs_order_size.png")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=29)
    parser.add_argument("--end", help="UTC end date (default: today at 00:00 UTC)")
    parser.add_argument("--notional-usd", type=float, default=50_000, help="Target entry notional at the book mid")
    parser.add_argument("--fee-bps", type=float, default=4.5,
                        help="Assumed taker fee in bps of walked notional per simulated fill (default 4.5, "
                             "Hyperliquid's base Tier 0 perp taker rate); set the rate that applies to you")
    parser.add_argument("--max-book-requests", type=int, default=600,
                        help="Maximum attempted book lookups, cached or fresh (1 to 1499); if a further lookup "
                             "is needed, the simulation ends at that decision")
    args = parser.parse_args()
    if not 1 <= args.days <= 30 or not 1 <= args.max_book_requests <= 1_499:
        parser.error("use 1 to 30 days and 1 to 1499 attempted execution minutes")
    if not math.isfinite(args.notional_usd) or args.notional_usd <= 0 or not math.isfinite(args.fee_bps) or args.fee_bps < 0:
        parser.error("enter a positive finite notional and a nonnegative finite fee")
    start, end = oxa.window(args.days, args.end)
    start_ts, end_ts = pd.to_datetime([start, end], unit="ms", utc=True)
    client = oxa.Client()
    client.session.hooks["response"].append(lambda response, *args, **kwargs: time.sleep(0.08))
    closes, candle_counts = candle_closes(client, start, end)
    if not closes.notna().any():
        raise SystemExit("No usable BTC candles in this window.")
    targets = momentum_targets(closes)
    fills, books, lags, attempts, skips, sim_end, cap_hit = simulate(client, closes, targets, args.notional_usd,
                                                                   args.fee_bps, args.max_book_requests)
    pnl = marked_pnl(closes.loc[:sim_end], fills)
    terminal, terminal_time, end_marked = terminal_pnl(pnl)
    sample_times, depth = depth_curve(books)
    sample_count = len(sample_times)
    ending_position = sum(f["signed_qty"] for f in fills)
    buy_count = sum(f["signed_qty"] > 0 for f in fills)
    summary = {
        "market": "BTC", "window": [oxa.iso(start), oxa.iso(end)], "effective_end": sim_end.isoformat(),
        "last_mark_time": terminal_time.isoformat(), "terminal_mark_at_effective_end": end_marked,
        "final_pnl_mark_rule": "P&L fields are marked at the close of the 1-minute candle ending at effective_end; "
                               "a flat position needs no price. If that close is missing while a position is open, "
                               "they use the last valid mark, at last_mark_time.",
        "open_position_without_final_close": bool(abs(ending_position) > 1e-12 and not end_marked),
        "candles": int(closes.notna().sum()), "missing_candles": int(closes.isna().sum()),
        "candle_counts": candle_counts, "decisions": len(targets),
        "entry_notional_usd": args.notional_usd, "taker_fee_bps": args.fee_bps,
        "trades": len(fills), "entries": buy_count, "exits": len(fills) - buy_count,
        "book_requests_attempted": attempts, "request_cap": args.max_book_requests, "request_cap_hit": cap_hit,
        "skipped_orders": dict(skips), "book_source_counts": dict(Counter(b.source for b in books)),
        "book_bid_levels_min_max": [min(len(b.bids) for b in books), max(len(b.bids) for b in books)] if books else None,
        "book_ask_levels_min_max": [min(len(b.asks) for b in books), max(len(b.asks) for b in books)] if books else None,
        "book_lag_ms": {"min": min(lags), "median": float(np.median(lags)), "max": max(lags)} if lags else None,
        "ending_position_btc": ending_position,
        "gross_pnl_usd": float(terminal["mid"]), "book_walk_pnl_usd": float(terminal["walk"]),
        "net_pnl_usd": float(terminal["net"]), "fees_usd": sum(f["fee_usd"] for f in fills),
        "average_cost_bps": {k: float(np.mean([f[f"{k}_bps"] for f in fills])) if fills else None for k in COSTS},
        "max_cost_bps": {k: max(f[f"{k}_bps"] for f in fills) if fills else None for k in COSTS},
        "slippage_sample_books": sample_count,
        "slippage_sample_rule": "evenly spaced indices among usable execution lookups",
        "slippage_sample_book_times": sample_times, "slippage_by_order_size": depth,
        "usage": client.receipt(),
    }
    out = Path("output")
    out.mkdir(exist_ok=True)
    draw_charts(out, pnl, terminal, fills, depth, sample_count, start_ts, sim_end, args.notional_usd, args.fee_bps)
    (out / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")
    print(f"{len(fills):,} simulated fills; mid-price P&L ${terminal['mid']:,.2f}; net P&L ${terminal['net']:,.2f}"
          f" at {terminal_time:%Y-%m-%d %H:%M} UTC")
    if cap_hit:
        print(f"Book lookup cap reached: the simulation ended at {sim_end:%Y-%m-%d %H:%M} UTC.")
    if ending_position:
        print(f"Open position at the end: {ending_position:.6f} BTC" + ("" if end_marked else ", no mark at the end"))
    print(client.receipt())


if __name__ == "__main__":
    main()
