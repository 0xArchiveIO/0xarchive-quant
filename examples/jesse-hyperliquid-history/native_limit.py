"""python native_limit.py  # after python jesse_csv.py; requires its API key

Save one live 30-day request per UTC day and coin. Compare only closed minutes.
Archive pages are reused because Jesse's CSV omits trade counts.
"""
import argparse
import csv
import json
import math
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import requests

import oxa
from jesse_csv import (COLUMNS, DATA, MINUTE, archive_rows, candle, check_jesse,
                       load_run, write_json)

URL = "https://api.hyperliquid.xyz/info"
TOLERANCE = 1e-9  # absolute volume in base units, or relative (whichever is larger)


def jesse_modes():
    check_jesse()
    from jesse.enums import exchanges
    from jesse.info import exchange_info

    return {"source": "jesse/info.py:447-460,704-720",
            "driver": "jesse/modes/import_candles_mode/drivers/Hyperliquid/HyperliquidPerpetualMain.py:42",
            **{name: exchange_info[name]["modes"] for name in
               (exchanges.HYPERLIQUID_PERPETUAL, exchanges.CUSTOM_DATA)}}


def snapshot(coin, stage):
    now = time.time_ns() // 1_000_000
    day = datetime.fromtimestamp(now / 1000, timezone.utc).date()
    cache = DATA / "cache" / f"native-{coin}-{day}.json"
    if cache.exists():
        return json.loads(cache.read_text()), cache, 0
    request = {"type": "candleSnapshot", "req": dict(coin=coin, interval="1m",
               startTime=now - 30 * oxa.DAY_MS, endTime=now)}
    response = requests.post(URL, json=request, timeout=60, allow_redirects=False)
    if response.status_code != 200:
        raise ValueError(f"Hyperliquid returned HTTP {response.status_code}")
    obj = dict(request=request, rows=response.json())
    write_json(stage / cache.name, obj)
    return obj, cache, 1


def trade_count(n):
    if type(n) is not int or n < 0:
        raise ValueError("Expected a nonnegative trade count")
    return n


def native_rows(obj, coin):
    req = obj["request"]["req"]
    out = {}
    if req["coin"] != coin or req["interval"] != "1m" or not obj["rows"]:
        raise ValueError("Missing or wrong native snapshot")
    for row in obj["rows"]:
        stamp = row["t"]
        values = [row[k] for k in "ochlv"]
        candle(stamp, values)
        if row["s"] != coin or row["i"] != "1m" or stamp in out:
            raise ValueError("Wrong or duplicate native candle")
        if req["startTime"] <= stamp < req["endTime"]:
            out[stamp] = (tuple(map(Decimal, values[:4])), float(row["v"]), trade_count(row["n"]))
    if not out:
        raise ValueError("No native candles inside the request")
    return out


def archive_overlap(client, summary, source, left, right):
    rows = archive_rows(client, summary["coin"], summary["start_ms"], summary["end_exclusive_ms"])
    overlap = {}
    with source.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        for (stamp, raw), row in zip(rows, reader, strict=True):
            values = [raw[k] for k in COLUMNS[1:]]
            if int(row["timestamp"]) != stamp or any(
                Decimal(row[k]) != Decimal(str(raw[k])) for k in COLUMNS[1:]
            ):
                raise ValueError("CSV and archive pages disagree")
            if left <= stamp < right:
                overlap[stamp] = (tuple(Decimal(str(x)) for x in values[:4]),
                                  float(raw["volume"]), trade_count(raw["trade_count"]))
    return overlap


def compare(archive, native, left, right):
    counts = dict(matched=0, mismatched=0, missing_archive_only=0, missing_native_only=0,
                  missing_both=0, ohlc_mismatches=0, volume_mismatches=0, trade_count_mismatches=0)
    price_counts: dict[str, int] = dict.fromkeys(COLUMNS[1:5], 0)
    worst = {}
    for stamp in range(left, right, MINUTE):
        if stamp not in archive or stamp not in native:
            which = ("missing_both" if stamp not in archive and stamp not in native else
                     "missing_archive_only" if stamp not in archive else "missing_native_only")
            counts[which] += 1
            continue
        prices, volume, trades = archive[stamp]
        p, v, n = native[stamp]
        volume_ok = math.isclose(volume, v, rel_tol=TOLERANCE, abs_tol=TOLERANCE)
        counts["ohlc_mismatches"] += prices != p
        counts["volume_mismatches"] += not volume_ok
        counts["trade_count_mismatches"] += trades != n
        counts["matched" if prices == p and volume_ok and trades == n else "mismatched"] += 1
        # Only aggregate extrema and times, no candle rows.
        deltas = {k: float(abs(a-b)) for k, a, b in zip(COLUMNS[1:5], prices, p)}
        for field, delta in deltas.items():
            price_counts[field] += delta != 0
        deltas.update(volume=abs(volume-v), trade_count=abs(trades-n))
        for field, delta in deltas.items():
            if field not in worst or delta > worst[field]["absolute_delta"]:
                worst[field] = dict(absolute_delta=delta, utc=oxa.iso(stamp) if delta else None)
    return dict(start=oxa.iso(left), end_exclusive=oxa.iso(right), minutes=(right-left)//MINUTE,
                volume_abs_and_rel_tol=TOLERANCE, worst=worst, price_mismatches=price_counts, **counts)


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    path, summary, source = load_run()
    client = oxa.Client()
    with TemporaryDirectory(dir=DATA) as tmp:
        stage = Path(tmp)
        obj, cache, requests_made = snapshot(summary["coin"], stage)
        native = native_rows(obj, summary["coin"])
        now = obj["request"]["req"]["endTime"]
        left = max(summary["start_ms"], min(native))
        right = min(summary["end_exclusive_ms"], max(native)+MINUTE, now-now%MINUTE)
        if left >= right:
            raise ValueError("No closed overlap. Use the recent default window.")
        archive = archive_overlap(client, summary, source, left, right)
        summary["native"] = dict(url=URL, request=obj["request"], requests=requests_made, requests_from_empty_cache=1,
                                 count=len(native), earliest=oxa.iso(min(native)), latest=oxa.iso(max(native)),
                                 earliest_ms=min(native), latest_ms=max(native),
                                 archive_recheck_requests=client.fetched,
                                 archive_recheck_credits=client.fresh_credits)
        summary["jesse_modes"] = jesse_modes()
        summary["overlap"] = compare(archive, native, left, right)
        summary.pop("backtest", None)
        write_json(stage / path.name, summary)
        if requests_made:
            (stage / cache.name).replace(cache)
        (stage / path.name).replace(path)
    print(summary["native"], summary["overlap"])


if __name__ == "__main__":
    main()
