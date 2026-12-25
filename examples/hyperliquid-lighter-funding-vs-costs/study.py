"""Does funding collected across Hyperliquid and Lighter cover both trades?

Long on one venue, short on the other, equal base size. Data comes from the
0xArchive API (order books, Hyperliquid oracle price) and from each venue's
public settled funding history. Fetched data is cached in data/ (book responses
as received, settlements and oracle prices reduced to hourly values) and is not
committed.
"""
import gzip
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

import oxa

COINS = ["BTC", "ETH", "SOL", "HYPE", "XRP"]
LIGHTER_MARKET_ID = {"BTC": 1, "ETH": 0, "SOL": 2, "HYPE": 24, "XRP": 7}
HOUR = 3_600_000
DAY = 24 * HOUR


def utc_ms(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp() * 1000)


START = utc_ms("2026-01-30")          # first whole day of Lighter L2 history (2026-01-29 02:13)
END = utc_ms("2026-12-21") + 13 * HOUR  # no book or settlement after this enters a result
OFFSETS = [5 * 60_000, 12 * HOUR + 5 * 60_000]  # 00:05 UTC (main) and 12:05 UTC (check)
SIZES = [1_000, 10_000, 100_000, 1_000_000]     # USD per leg
HOLDS = [1, 3, 7, 30]
MAX_HOLD = 60
REPORT_HOLDS = [1, 3, 7, 14, 30, 45, 60]  # marked on the main chart
LOOKBACK_HOURS = 24
MAX_BOOK_LAG_MS = 180_000   # Lighter checkpoint must fall within this of the target time
MAX_SKEW_MS = 5_000         # Hyperliquid book against Lighter book
# Base-tier taker fees in bps of fill notional, read 2026-12-22 (see README).
HL_TAKER_BPS = 4.5
LIGHTER_TAKER_BPS = {"Standard": 0.0, "Plus": 1.0, "Advanced (0 LIT)": 2.8}

DATA = Path("data")


# ---------------------------------------------------------------- fetching
class Clients(threading.local):
    every = []

    def __init__(self):
        self.client = oxa.Client(str(DATA / "cache"))
        Clients.every.append(self.client)


_local = None


def api():
    global _local
    if _local is None:
        _local = Clients()
    return _local.client


def cached(name, build):
    path = DATA / "derived" / f"{name}.json.gz"
    if path.exists():
        with gzip.open(path, "rt") as fh:
            return json.load(fh)
    value = build()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt") as fh:
        json.dump(value, fh)
    tmp.replace(path)
    return value


def public(method, url, **kwargs):
    """A venue's own public endpoint. No 0xArchive key is sent here."""
    for attempt in range(8):
        r = requests.request(method, url, timeout=60, **kwargs)
        if r.status_code == 200:
            time.sleep(0.5)
            return r.json()
        if r.status_code != 429 and r.status_code < 500:
            break
        time.sleep(3 * (attempt + 1))
    r.raise_for_status()


def parse_ms(timestamp):
    return int(pd.Timestamp(timestamp).value // 1_000_000)


def settled_hyperliquid(coin, first, last):
    """{hour_ms: rate} from Hyperliquid's fundingHistory (settled, hourly)."""
    out, start = {}, first - 60_000
    while True:
        rows = public("POST", "https://api.hyperliquid.xyz/info",
                      json={"type": "fundingHistory", "coin": coin, "startTime": start, "endTime": last + 60_000})
        for row in rows:
            out[round(row["time"] / HOUR) * HOUR] = float(row["fundingRate"])
        if len(rows) < 500:
            return out
        start = rows[-1]["time"] + 1


def settled_lighter(coin, first, last):
    """{hour_ms: [rate fraction, USD a long pays per 1 unit]} from Lighter's fundings."""
    out, lo = {}, first
    while lo <= last:
        hi = min(lo + 600 * HOUR, last)
        rows = public("GET", "https://mainnet.zklighter.elliot.ai/api/v1/fundings", params=dict(
            market_id=LIGHTER_MARKET_ID[coin], resolution="1h",
            start_timestamp=lo // 1000, end_timestamp=hi // 1000, count_back=700))["fundings"]
        for row in rows:
            sign = {"long": 1, "short": -1}[row["direction"]]  # who pays
            out[row["timestamp"] * 1000] = [sign * float(row["rate"]) / 100, sign * float(row["value"])]
        lo = hi + HOUR
    return out


def oracle_hyperliquid(coin, first, last):
    """{hour_ms: oracle price}: the 0xArchive sample nearest each hour, at most 5 minutes away."""
    params = dict(start=first - 300_000, end=last + 300_000, limit=1000)
    best = {}
    while True:
        body = api().get(f"/v1/hyperliquid/openinterest/{coin}", params, cache=False)
        for row in body["data"]:
            t = parse_ms(row["timestamp"])
            hour = round(t / HOUR) * HOUR
            distance = abs(t - hour)
            if distance <= 300_000 and row.get("oracle_price") is not None and distance < best.get(hour, (HOUR,))[0]:
                best[hour] = (distance, float(row["oracle_price"]))
        cursor = (body.get("meta") or {}).get("next_cursor")
        if not cursor:
            return {hour: price for hour, (_, price) in best.items()}
        params = dict(params, cursor=cursor)


def observations_check(funding, first=utc_ms("2026-12-12"), days=3):
    """How 0xArchive funding observations line up with each venue's settled rate."""
    rows = []
    for coin in COINS:
        seen = {}
        for venue in ("hyperliquid", "lighter"):
            params = dict(start=first, end=first + days * DAY + 120_000, limit=1000)
            seen[venue] = [(parse_ms(r["timestamp"]), float(r["funding_rate"]))
                           for r in api().pages(f"/v1/{venue}/funding/{coin}", params)]
        for venue, column in (("hyperliquid", "hl_rate"), ("lighter", "lt_rate")):
            times = np.array([t for t, _ in seen[venue]])
            gaps = []
            for hour in range(first + HOUR, first + days * DAY, HOUR):
                # Hyperliquid shows the running estimate: take the last sample before the hour.
                # Lighter shows the last settled rate: take the sample a minute after the hour.
                if venue == "hyperliquid":
                    k = int(np.searchsorted(times, hour)) - 1
                    found = k >= 0 and hour - times[k] <= 120_000
                else:
                    k = int(np.searchsorted(times, hour + 60_000))
                    found = k < len(times) and times[k] - (hour + 60_000) <= 120_000
                if not found or np.isnan(funding[coin].at[hour, column]):
                    continue
                gaps.append(abs(seen[venue][k][1] - funding[coin].at[hour, column]))
            gaps = np.array(gaps) * 1e4
            rows.append({"Coin": coin, "Venue": venue, "Hours": len(gaps),
                         "Within 0.01 bps of settled": f"{100 * (gaps <= 0.01).mean():.1f}%",
                         "Largest gap (bps)": round(float(gaps.max()), 4)})
    return pd.DataFrame(rows)


def settlements(coin):
    """Hourly frame: cash a long pays per 1 unit on each venue (NaN = missing)."""
    first, last = START - 8 * DAY, END
    hl = cached(f"hl_funding_{coin}_{first}_{last}", lambda: settled_hyperliquid(coin, first, last))
    lt = cached(f"lt_funding_{coin}_{first}_{last}", lambda: settled_lighter(coin, first, last))
    oracle = cached(f"hl_oracle_{coin}_{first}_{last}", lambda: oracle_hyperliquid(coin, first, last))
    hl, lt, oracle = [{int(k): v for k, v in m.items()} for m in (hl, lt, oracle)]
    index = np.arange(first - first % HOUR, last + 1, HOUR)
    frame = pd.DataFrame(index=index)
    frame["hl_rate"] = [hl.get(t, np.nan) for t in index]
    frame["hl_oracle"] = [oracle.get(t, np.nan) for t in index]
    frame["lt_rate"] = [lt.get(t, [np.nan, np.nan])[0] for t in index]
    frame["hl_cash"] = frame.hl_rate * frame.hl_oracle
    frame["lt_cash"] = [lt.get(t, [np.nan, np.nan])[1] for t in index]
    return frame


def levels(side, cap_usd=4_000_000):
    """[price, cumulative size] arrays, best first, trimmed past cap_usd of notional."""
    px = np.array([float(x["px"]) for x in side])
    sz = np.array([float(x["sz"]) for x in side])
    keep = int(np.searchsorted(np.cumsum(px * sz), cap_usd)) + 1
    return px[:keep], np.cumsum(sz[:keep])


def make_book(row):
    bids, asks = levels(row["bids"]), levels(row["asks"])
    return dict(t=parse_ms(row["timestamp"]), bids=bids, asks=asks,
                mid=(bids[0][0] + asks[0][0]) / 2)


def book_pair(coin, target):
    """Lighter checkpoint at or after target, then the first Hyperliquid book at or after it.

    Returns (status, {venue: book}).
    """
    body = api().get(f"/v1/lighter/orderbook/{coin}/history",
                     dict(start=target, end=target + MAX_BOOK_LAG_MS, limit=1))
    if not body["data"] or not body["data"][0]["bids"] or not body["data"][0]["asks"]:
        return "no_lighter_book", None
    lt = make_book(body["data"][0])
    body = api().get(f"/v1/hyperliquid/orderbook/{coin}/history",
                     dict(start=lt["t"], end=lt["t"] + 60_000, limit=1))
    if not body["data"] or not body["data"][0]["bids"] or not body["data"][0]["asks"]:
        return "no_hyperliquid_book", None
    hl = make_book(body["data"][0])
    if abs(hl["t"] - lt["t"]) > MAX_SKEW_MS:
        return "skew", None
    if any(b["bids"][0][0] >= b["asks"][0][0] for b in (hl, lt)):
        return "crossed", None
    books = {"hyperliquid": hl, "lighter": lt}
    return "ok", books


def targets():
    return [day + off for off in OFFSETS
            for day in range(START, END, DAY) if day + off <= END]


def load():
    """All settlements and book pairs. Returns (funding, books, status, data receipt)."""
    funding, books, status = {}, {}, {}
    with ThreadPoolExecutor(8) as pool:
        for coin, frame in zip(COINS, pool.map(settlements, COINS)):
            funding[coin] = frame
        jobs = [(coin, t) for coin in COINS for t in targets()]
        for job, (state, pair) in zip(jobs, pool.map(lambda j: book_pair(*j), jobs)):
            status[job] = state
            if pair:
                books[job] = pair
    receipt = {k: sum(getattr(c, k) for c in Clients.every)
               for k in ("requests", "credits", "fetched", "cache_hits")}
    return funding, books, status, receipt


# ---------------------------------------------------------------- one trade
def vwap(side, qty):
    """Average price to take qty against [price, cumulative size]; None if too shallow."""
    px, cum = side
    k = int(np.searchsorted(cum, qty - 1e-12))
    if k >= len(px):
        return None
    before = cum[k - 1] if k else 0.0
    return float((np.dot(px[:k], np.diff(cum[:k], prepend=0.0)) + px[k] * (qty - before)) / qty)


def direction(frame, at, lookback=LOOKBACK_HOURS):
    """Venue to SHORT, from settlements at or before `at`: the one whose longs paid more."""
    last = at // HOUR * HOUR
    window = frame.loc[last - (lookback - 1) * HOUR:last]
    spread = (window.hl_cash - window.lt_cash).to_numpy()
    if len(spread) != lookback or np.isnan(spread).any() or spread.sum() == 0:
        return None
    return "hyperliquid" if spread.sum() > 0 else "lighter"


def held_funding(frame, entry_t, exit_t, short):
    """USD per 1 unit received by the pair over settlements in (entry_t, exit_t]."""
    first, last = entry_t // HOUR * HOUR + HOUR, exit_t // HOUR * HOUR
    window = frame.loc[first:last]
    spread = (window.hl_cash - window.lt_cash).to_numpy()
    if len(spread) != (last - first) // HOUR + 1 or np.isnan(spread).any():
        return None
    total = float(spread.sum())
    return total if short == "hyperliquid" else -total


def trade(entry, exit_, frame, short, usd):
    """One pair trade. All *_bps are per leg entry notional; net excludes fees.

    Returns a dict, or a string naming why it cannot be priced.
    """
    long = "lighter" if short == "hyperliquid" else "hyperliquid"
    L0, S0 = entry[long], entry[short]
    L1, S1 = exit_[long], exit_[short]
    ref = (L0["mid"] + S0["mid"]) / 2
    qty = usd / ref
    buy0, sell0 = vwap(L0["asks"], qty), vwap(S0["bids"], qty)
    sell1, buy1 = vwap(L1["bids"], qty), vwap(S1["asks"], qty)
    if None in (buy0, sell0, sell1, buy1):
        return "shallow_entry" if None in (buy0, sell0) else "shallow_exit"
    received = held_funding(frame, entry["lighter"]["t"], exit_["lighter"]["t"], short)
    if received is None:
        return "missing_settlement"
    bps = 1e4 / ref
    price = (sell1 - buy0) + (sell0 - buy1)
    mid_move = (L1["mid"] - L0["mid"]) - (S1["mid"] - S0["mid"])
    fills = {long: (buy0 + sell1) / ref, short: (sell0 + buy1) / ref}
    return dict(
        funding_bps=received * bps,
        gap_bps=mid_move * bps,                 # change in the price difference between legs
        book_bps=(price - mid_move) * bps,      # half spread and depth walked, four fills
        gross_bps=(received + price) * bps,
        entry_gap_bps=(L0["mid"] - S0["mid"]) * bps,
        exit_gap_bps=(L1["mid"] - S1["mid"]) * bps,
        entry_book_bps=(buy0 - L0["mid"] + S0["mid"] - sell0) * bps,
        hl_turn=fills["hyperliquid"],           # Hyperliquid fill notional / leg notional
        lt_turn=fills["lighter"],
    )


def later_exits(books, coin, target):
    """Stored book pairs on the 12-hour grid from `target` on, oldest first."""
    for t in range(target, END + 1, 12 * HOUR):
        if (coin, t) in books:
            yield books[(coin, t)]


def trades(funding, books, holds, sizes=SIZES, offset=OFFSETS[0], lookback=LOOKBACK_HOURS, delay_exit=False):
    """Every entry on the daily grid at `offset`. Returns (frame of trades, skip counts).

    With `delay_exit`, a position whose scheduled exit cannot be priced stays
    open, still paying and receiving funding, until the next stored book pair
    that can price it.
    """
    rows, skipped = [], {}
    for coin in COINS:
        frame = funding[coin]
        for day in range(START, END, DAY):
            t = day + offset
            for hold in holds:
                if t + hold * DAY > END:
                    continue
                entry, exit_ = books.get((coin, t)), books.get((coin, t + hold * DAY))
                reason = None
                if not entry:
                    reason = "no_entry_book"
                else:
                    short = direction(frame, entry["lighter"]["t"], lookback)
                    if short is None:
                        reason = "no_signal"
                for usd in sizes:
                    if reason:
                        out = reason
                    elif not delay_exit:
                        out = trade(entry, exit_, frame, short, usd) if exit_ else "no_exit_book"
                    else:
                        out = "no_exit_book"
                        for later in later_exits(books, coin, t + hold * DAY):
                            out = trade(entry, later, frame, short, usd)
                            if out != "shallow_exit":
                                break
                    if isinstance(out, str):
                        skipped[(hold, usd, out)] = skipped.get((hold, usd, out), 0) + 1
                    else:
                        rows.append(dict(out, coin=coin, t=t, day=(day - START) // DAY,
                                         hold=hold, size=usd, short=short))
    return pd.DataFrame(rows), skipped


def net(frame, hl_bps=HL_TAKER_BPS, lt_bps=0.0):
    return frame.gross_bps - hl_bps * frame.hl_turn - lt_bps * frame.lt_turn


# ---------------------------------------------------------------- statistics
def block_bootstrap(values, days, hold, draws=4000, seed=7, block=None):
    """95% intervals for the mean and the share positive.

    Circular block bootstrap, so every entry day is drawn equally often.
    Resamples blocks of consecutive entry days, keeping every coin of a day
    together, so overlapping holds and same-day moves are not counted as independent.
    """
    n_days = int(days.max()) + 1
    total = np.bincount(days, weights=values, minlength=n_days)
    wins = np.bincount(days, weights=(values > 0).astype(float), minlength=n_days)
    count = np.bincount(days, minlength=n_days).astype(float)
    block = min(block or max(7, 2 * hold), n_days)
    rng = np.random.default_rng(seed)
    starts = rng.integers(0, n_days, size=(draws, int(np.ceil(n_days / block))))
    index = (starts[..., None] + np.arange(block)).reshape(draws, -1)[:, :n_days] % n_days
    n = count[index].sum(1)
    ok = n > 0
    out = {}
    for name, series in (("mean", total), ("share", wins)):
        stat = series[index].sum(1)[ok] / n[ok]
        out[name] = np.percentile(stat, [2.5, 97.5]).tolist()
    return out


def non_overlapping(values, days, coins, hold):
    """Mean net for each of the `hold` phases of non-overlapping holds.

    `trades_per_coin` is the median count of priced trades behind one coin in one phase.
    """
    phases = [p for p in range(hold) if (days % hold == p).any()]
    means = [values[days % hold == p].mean() for p in phases]
    counts = pd.Series(1, index=[coins, days % hold]).groupby(level=[0, 1]).size()
    return dict(min=float(min(means)), median=float(np.median(means)), max=float(max(means)),
                trades_per_coin=float(counts.median()))


def describe(frame, lt_bps=0.0, hl_bps=HL_TAKER_BPS, intervals=False):
    values = net(frame, hl_bps, lt_bps).to_numpy()
    out = dict(n=len(values), mean=float(values.mean()), median=float(np.median(values)),
               share_positive=float((values > 0).mean()))
    if intervals and len(values) >= 30:
        days, hold = frame.day.to_numpy(), int(frame.hold.iloc[0])
        ci = block_bootstrap(values, days, hold)
        out.update(mean_ci=ci["mean"], share_ci=ci["share"],
                   non_overlapping=non_overlapping(values, days, frame.coin.to_numpy(), hold))
    return out


def payback(funding, books, usd=10_000, lt_bps=0.0, horizon_days=30):
    """Hours until settled funding covers the costs known at entry (fees twice, book cost twice)."""
    hours = []
    for coin in COINS:
        frame = funding[coin]
        for day in range(START, END - horizon_days * DAY, DAY):
            entry = books.get((coin, day + OFFSETS[0]))
            if not entry:
                continue
            t = entry["lighter"]["t"]
            short = direction(frame, t)
            if short is None:
                continue
            out = trade(entry, entry, frame, short, usd)
            if isinstance(out, str):
                continue
            cost = -out["book_bps"] + HL_TAKER_BPS * out["hl_turn"] + lt_bps * out["lt_turn"]
            first = t // HOUR * HOUR + HOUR
            window = frame.loc[first:first + (horizon_days * 24 - 1) * HOUR]
            spread = (window.hl_cash - window.lt_cash).to_numpy()
            if len(spread) != horizon_days * 24 or np.isnan(spread).any():
                continue
            ref = (entry["hyperliquid"]["mid"] + entry["lighter"]["mid"]) / 2
            got = np.cumsum(spread if short == "hyperliquid" else -spread) * 1e4 / ref
            hit = np.nonzero(got >= cost)[0]
            hours.append(int(hit[0]) + 1 if len(hit) else np.inf)
    hours = np.array(hours)
    med = float(np.median(hours))
    return dict(n=len(hours), horizon_days=horizon_days,
                median_days=None if np.isinf(med) else med / 24,
                share_covered={str(d): float((hours <= d * 24).mean()) for d in HOLDS})


def breakeven_hold(curve):
    """First holding day from which mean net stays at or above zero, else None."""
    good = None
    for hold, mean in curve:
        if mean < 0:
            good = None
        elif good is None:
            good = hold
    return good


def same_entries(ten, holds=REPORT_HOLDS):
    """The same coin and entry day at every holding period, so only the hold changes.

    An entry is kept only if it is priced at all of `holds`. `steps` are
    per-entry differences between two holding periods, bootstrapped with blocks
    sized for the longer one.
    """
    wide = ten[ten.hold.isin(holds)]
    wide = wide[wide.groupby(["coin", "t"]).hold.transform("size") == len(holds)]
    rows = [dict(hold=h, accounts={name: describe(wide[wide.hold == h], fee, intervals=True)
                                   for name, fee in LIGHTER_TAKER_BPS.items()}) for h in holds]
    at = {h: wide[wide.hold == h].set_index(["coin", "day"]).sort_index() for h in holds}
    steps = []
    for start, end in ((1, 7), (7, 30), (30, 60)):
        diff = net(at[end]) - net(at[start])
        days = diff.index.get_level_values("day").to_numpy()
        steps.append(dict(start=start, end=end, mean=float(diff.mean()),
                          mean_ci=block_bootstrap(diff.to_numpy(), days, end)["mean"]))
    entry_t = wide[wide.hold == holds[0]].t
    return dict(entries=len(entry_t), first_entry=oxa.iso(int(entry_t.min()))[:10],
                last_entry=oxa.iso(int(entry_t.max()))[:10], holds=rows, steps=steps)


def analyze(funding, books, status):
    all_holds = list(range(1, MAX_HOLD + 1))
    main, skipped = trades(funding, books, all_holds)
    res = dict(
        window=dict(start=oxa.iso(START), end=oxa.iso(END), coins=COINS,
                    entries="daily at 00:05 UTC", direction=f"short the venue whose longs paid more over the previous {LOOKBACK_HOURS} settled hours"),
        fees_bps=dict(hyperliquid=HL_TAKER_BPS, lighter=LIGHTER_TAKER_BPS),
    )
    res["book_pairs"] = pd.Series([v for (c, t), v in status.items() if t % DAY == OFFSETS[0]]).value_counts().to_dict()
    res["settlement_hours_missing"] = {
        c: {k: int(funding[c].loc[START:END - HOUR, k].isna().sum()) for k in ("hl_rate", "hl_oracle", "lt_cash")}
        for c in COINS}

    headline = []
    for usd in SIZES:
        for hold in HOLDS:
            part = main[(main["size"] == usd) & (main.hold == hold)]
            if part.empty:
                continue
            row = dict(size=usd, hold=hold,
                       funding=float(part.funding_bps.mean()), gap=float(part.gap_bps.mean()),
                       book=float(part.book_bps.mean()),
                       gap_abs_change_median=float(part.gap_bps.abs().median()),
                       gap_p5=float(part.gap_bps.quantile(0.05)), gap_p95=float(part.gap_bps.quantile(0.95)),
                       hl_fee=float(HL_TAKER_BPS * part.hl_turn.mean()),
                       funding_positive=float((part.funding_bps > 0).mean()))
            row["accounts"] = {name: describe(part, fee, intervals=True)
                               for name, fee in LIGHTER_TAKER_BPS.items()}
            shallow = {k: skipped.get((hold, usd, k), 0) for k in ("shallow_entry", "shallow_exit")}
            row["unfillable_share"] = sum(shallow.values()) / (len(part) + sum(shallow.values()))
            headline.append(row)
    res["headline"] = headline
    res["skipped_10k"] = {str(h): {k: v for (hh, u, k), v in skipped.items() if hh == h and u == 10_000}
                          for h in HOLDS}
    res["unfillable_by_coin"] = {
        c: {str(u): round(1 - len(main[(main.coin == c) & (main["size"] == u) & (main.hold == 1)])
                          / max(1, len(main[(main.coin == c) & (main["size"] == 1_000) & (main.hold == 1)])), 4)
            for u in SIZES} for c in COINS}

    ten = main[main["size"] == 10_000]
    res["by_coin"] = [dict(coin=c, hold=h, funding=float(p.funding_bps.mean()), **describe(p))
                      for c in COINS for h in HOLDS for p in [ten[(ten.coin == c) & (ten.hold == h)]]]

    curve = {}
    for name, fee in LIGHTER_TAKER_BPS.items():
        curve[name] = [(h, float(net(p, lt_bps=fee).mean()), float((net(p, lt_bps=fee) > 0).mean()))
                       for h, p in ten.groupby("hold")]
    res["curve_10k"] = curve
    res["breakeven_hold_days"] = {name: breakeven_hold([(h, m) for h, m, _ in c]) for name, c in curve.items()}
    later, unpriced = trades(funding, books, REPORT_HOLDS, sizes=[10_000], delay_exit=True)
    res["holds_10k"] = []
    for h in REPORT_HOLDS:
        p, q = ten[ten.hold == h], later[later.hold == h]
        before_gap = net(p) - p.gap_bps          # funding minus fees and book costs
        res["holds_10k"].append(dict(
            hold=h, entries=len(p), first_entry=oxa.iso(int(p.t.min()))[:10], last_entry=oxa.iso(int(p.t.max()))[:10],
            accounts={name: describe(p, fee, intervals=True) for name, fee in LIGHTER_TAKER_BPS.items()},
            without_price_gap=dict(mean=float(before_gap.mean()), median=float(before_gap.median()),
                                   share_positive=float((before_gap > 0).mean())),
            skipped={k: v for (hh, u, k), v in skipped.items() if hh == h and u == 10_000},
            delayed_exit=dict(still_unpriced=unpriced.get((h, 10_000, "no_exit_book"), 0),
                              **describe(q, intervals=True)),
            block_length_check={str(block): block_bootstrap(net(p).to_numpy(), p.day.to_numpy(), h, block=block)["mean"]
                                for block in (30, 60, 90)} if h >= 30 else None))
    # Every entry day that can be held 60 days, with late exits where needed.
    res["same_entries_10k"] = same_entries(later[later.day <= (END - START - OFFSETS[0]) // DAY - MAX_HOLD])

    wide = main[main.hold == 7]
    wide = wide[wide.groupby(["coin", "t"])["size"].transform("size") == len(SIZES)]
    res["same_entries_by_size_7d"] = [dict(size=usd, **describe(wide[wide["size"] == usd])) for usd in SIZES]
    res["payback_10k"] = {name: payback(funding, books, lt_bps=fee) for name, fee in LIGHTER_TAKER_BPS.items()}

    fee_grid = []
    for hl_bps in (4.5, 2.4, 0.0):
        for lt_bps in (0.0, 1.0, 2.8):
            for h in HOLDS:
                p = ten[ten.hold == h]
                fee_grid.append(dict(hl_bps=hl_bps, lighter_bps=lt_bps, hold=h, **describe(p, lt_bps, hl_bps)))
    res["fee_sensitivity_10k"] = fee_grid

    checks = []
    for label, kwargs in [("direction from 1 hour", dict(lookback=1)),
                          ("direction from 24 hours (main)", {}),
                          ("direction from 7 days", dict(lookback=168)),
                          ("entries at 12:05 UTC", dict(offset=OFFSETS[1]))]:
        alt, _ = trades(funding, books, HOLDS, sizes=[10_000], **kwargs)
        for h in HOLDS:
            p = alt[alt.hold == h]
            checks.append(dict(check=label, hold=h, funding=float(p.funding_bps.mean()), **describe(p)))
    res["robustness_10k"] = checks

    # Known at entry: only enter when recent funding, if it lasted the whole hold, would pay the costs.
    gated = []
    for h in HOLDS:
        p = ten[ten.hold == h].copy()
        recent = []
        for row in p.itertuples():
            f = funding[row.coin]
            last = books[(row.coin, row.t)]["lighter"]["t"] // HOUR * HOUR
            w = f.loc[last - (LOOKBACK_HOURS - 1) * HOUR:last]
            pair = books[(row.coin, row.t)]
            ref = (pair["hyperliquid"]["mid"] + pair["lighter"]["mid"]) / 2
            recent.append(abs((w.hl_cash - w.lt_cash).sum()) * 1e4 / ref)
        cost = 2 * HL_TAKER_BPS + 2 * p.entry_book_bps
        p = p[np.array(recent) * h > cost.to_numpy()]
        gated.append(dict(hold=h, **(describe(p, intervals=True) if len(p) else dict(n=0))))
    res["entry_filter_10k"] = gated
    return res, main


# ---------------------------------------------------------------- charts
def chart_main(res, path):
    plt = oxa.style()
    fig, (a, b) = plt.subplots(2, 1, figsize=(9, 10), sharex=True, height_ratios=[3, 2])
    colors = dict(zip(LIGHTER_TAKER_BPS, (oxa.GREEN, oxa.AMBER, oxa.RED)))
    styles = {"Standard": "-", "Plus": "--"}
    for name, curve in res["curve_10k"].items():
        h = [x[0] for x in curve]
        a.plot(h, [x[1] for x in curve], color=colors[name], lw=2.2, ls=styles.get(name, ":"),
               label=f"{name.split(' (')[0]}: {LIGHTER_TAKER_BPS[name]:g} bps")
        b.plot(h, [100 * x[2] for x in curve], color=colors[name], lw=2.2, ls=styles.get(name, ":"))
    for r in res["holds_10k"]:
        std = r["accounts"]["Standard"]
        for ax, key, ci, scale in ((a, "mean", "mean_ci", 1), (b, "share_positive", "share_ci", 100)):
            v, (lo, hi) = scale * std[key], [scale * x for x in std[ci]]
            ax.errorbar(r["hold"], v, yerr=[[v - lo], [hi - v]], color=oxa.GREEN, capsize=4, marker="o")
    a.axhline(0, color=oxa.INK, lw=1)
    b.axhline(50, color=oxa.MUTED, lw=1, ls="--")
    b.text(1, 53, "50%: half of entries end positive", fontsize=12, color="#374151", va="bottom")
    a.set_ylabel("Mean net result (bps of one leg)", fontsize=13)
    b.set_ylabel("Entries ending positive (%)", fontsize=13)
    b.set_ylim(0, 100)
    b.set_xlabel("Holding period (days)", fontsize=13)
    a.legend(loc="upper left", fontsize=12, title="Lighter fee per fill", title_fontsize=12, alignment="left")
    b.set_xlim(0, MAX_HOLD + 1.5)
    b.set_xticks(REPORT_HOLDS)
    for ax in (a, b):
        ax.tick_params(labelsize=12)
    fig.tight_layout(rect=(0, 0, 1, 0.875))
    fig.align_ylabels()
    for y, text, size, weight in (
            (0.985, "Funding and price gap, minus entry and exit costs", 18, "bold"),
            (0.954, "on both legs (four fills), $10,000 per leg", 18, "bold"),
            (0.918, "Direction: short the venue whose longs paid more over the 24 hourly", 13, "normal"),
            (0.893, "settlements before entry. Hyperliquid 4.5 bps per fill on every line.", 13, "normal")):
        fig.text(0.01, y, text, fontsize=size, weight=weight, va="top", ha="left")
    last = {r["hold"]: datetime.fromisoformat(r["last_entry"]).strftime("%b %d") for r in res["holds_10k"]}
    late = {r["hold"]: r["delayed_exit"]["mean"] for r in res["holds_10k"]}
    spanning = [r["hold"] for r in res["holds_10k"]
                if r["accounts"]["Standard"]["mean_ci"][0] <= 0 <= r["accounts"]["Standard"]["mean_ci"][1]]
    oxa.source_note(fig, "Bars: 95% block bootstrap intervals, Lighter Standard. Mean intervals\n"
                         f"at {', '.join(map(str, spanning[:-1]))} and {spanning[-1]} days span zero.\n"
                         "Longer holds use earlier entries. Last entry:\n"
                         f"{last[1]} for 1 day, {last[60]} for 60 days.\n"
                         "Entries with no usable exit book are left out. Closing them at the\n"
                         f"next usable book gives {late[30]:.1f} bps at 30 days, {late[45]:.1f} at 45, {late[60]:.1f} at 60.\n"
                         "BTC, ETH, SOL, HYPE, XRP, 2026. Simulated against stored order books.\n"
                         "Data: 0xArchive API and venue funding history.", size=12)
    fig.savefig(path)
    plt.close(fig)


def chart_parts(res, path, account="Standard"):
    plt = oxa.style()
    fig, axes = plt.subplots(1, 4, figsize=(12, 4.6), sharey=False)
    for ax, hold in zip(axes, HOLDS):
        rows = [r for r in res["headline"] if r["hold"] == hold]
        x = np.arange(len(rows))
        parts = [("Funding", [r["funding"] for r in rows], oxa.GREEN),
                 ("Fees", [-r["hl_fee"] for r in rows], oxa.MUTED),
                 ("Spread and depth", [r["book"] for r in rows], oxa.AMBER),
                 ("Price gap change", [r["gap"] for r in rows], "#7C3AED")]
        low, high = np.zeros(len(rows)), np.zeros(len(rows))
        for label, values, color in parts:
            v = np.array(values)
            ax.bar(x, v, bottom=np.where(v >= 0, high, low), color=color, width=0.65, label=label)
            high += np.maximum(v, 0)
            low += np.minimum(v, 0)
        ax.plot(x, [r["accounts"][account]["mean"] for r in rows], "D", color=oxa.INK, label="Net")
        ax.axhline(0, color=oxa.INK, lw=0.8)
        ax.set_title(f"{hold} day" + ("s" if hold > 1 else ""), fontsize=12)
        ax.set_xticks(x, [{1000: "$1k", 10000: "$10k", 100000: "$100k", 1000000: "$1M"}[r["size"]] for r in rows])
    top = max(ax.get_ylim()[1] for ax in axes)
    bottom = min(ax.get_ylim()[0] for ax in axes)
    for ax in axes:
        ax.set_ylim(bottom, top)
        ax.set_axisbelow(True)
    axes[0].set_ylabel("Mean per entry (bps of one leg)")
    handles, labels = axes[0].get_legend_handles_labels()
    fig.tight_layout(rect=(0, 0, 1, 0.88))
    fig.legend(handles, labels, ncol=5, loc="upper center", bbox_to_anchor=(0.5, 0.95))
    fig.suptitle("Where the result comes from, by holding period and size per leg (Lighter Standard)", x=0.01, ha="left", weight="bold")
    oxa.source_note(fig, "\\$100k and \\$1M exclude entries whose visible depth was too shallow (Hyperliquid shows 20 levels a side).")
    fig.savefig(path)
    plt.close(fig)


def tables(res):
    """The notebook's summary tables."""
    money = {1000: "$1k", 10000: "$10k", 100000: "$100k", 1000000: "$1M"}
    rows = []
    for r in res["headline"]:
        s, p, a = (r["accounts"][k] for k in LIGHTER_TAKER_BPS)
        rows.append({
            "Size per leg": money[r["size"]], "Days held": r["hold"], "Entries": s["n"],
            "Funding": round(r["funding"], 2), "HL fees": round(-r["hl_fee"], 2),
            "Spread+depth": round(r["book"], 2), "Gap change": round(r["gap"], 2),
            "Net, Standard": round(s["mean"], 2), "95% interval": f"{s['mean_ci'][0]:.1f} to {s['mean_ci'][1]:.1f}",
            "Positive": f"{100 * s['share_positive']:.0f}%",
            "Net, Plus": round(p["mean"], 2), "Net, Advanced": round(a["mean"], 2),
            "Too shallow": f"{100 * r['unfillable_share']:.1f}%"})
    return pd.DataFrame(rows)
