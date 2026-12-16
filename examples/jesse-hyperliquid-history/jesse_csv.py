"""Export Hyperliquid 1m history to Jesse Custom Data, leaving gaps intact.

python jesse_csv.py
python jesse_csv.py --start 2025-04-01 --end 2026-12-01

Outputs go in data/. Windows longer than 29 days use summary_full.json.
The CSV is replaced on success, so backtest it before changing windows.
"""
import argparse
import csv
import hashlib
import json
import math
import re
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

import oxa

DATA = Path("data")
MINUTE = 60_000
COLUMNS = ("timestamp", "open", "close", "high", "low", "volume")
EXCHANGE = "Custom Data"


def check_jesse():
    if version("jesse") != "3.7.5":
        raise ValueError("This example requires jesse==3.7.5")


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def write_json(path, obj):
    path.write_text(json.dumps(obj, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def load_run(full=False):
    path = DATA / ("summary_full.json" if full else "summary.json")
    summary = json.loads(path.read_text(encoding="utf-8"))
    source = DATA / summary["csv"]
    if source.parent != DATA or digest(source) != summary["csv_sha256"]:
        raise ValueError("CSV has changed. Run jesse_csv.py again for this window.")
    return path, summary, source


def minute_ms(value):
    # Require the archive's UTC representation, including any fractional digits.
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:00(?:\.0+)?Z", value
    ):
        raise ValueError("Expected a UTC minute boundary")
    return int(datetime.fromisoformat(value[:-1] + "+00:00").timestamp()) * 1000


def candle(timestamp, values):
    # A seconds timestamp can itself be divisible by 60,000.
    if type(timestamp) is not int or not 10**12 <= timestamp < 10**13 or timestamp % MINUTE:
        raise ValueError("Expected a minute boundary in Unix milliseconds")
    if any(type(x) not in (float, int, str) for x in values):
        raise ValueError("Missing or invalid OHLCV")
    op, close, high, low, volume = map(float, values)
    if not all(map(math.isfinite, (op, close, high, low, volume))):
        raise ValueError("Nonfinite OHLCV")
    if not 0 < low <= min(op, close) <= max(op, close) <= high or volume < 0:
        raise ValueError(f"Invalid OHLCV at {timestamp}")
    return timestamp, op, close, high, low, volume


def coverage_floor(client, coin):
    """Optional paid-key check. Use the server's cutoff, never a guessed date."""
    path = f"/v1/hyperliquid/candles/{coin}"
    cached = Path(client.cache_dir) / f"floor-{coin}-{datetime.now(timezone.utc).date()}.json"
    if cached.exists():
        return dict(json.loads(cached.read_text()), requests=0)
    old = 1_609_459_200_000  # one minute on 2021-01-01, before the venue launched
    params = dict(interval="1m", start=old, end=old + MINUTE - 1, limit=1)
    response = client.session.get(oxa.API + path, params=params, timeout=30, allow_redirects=False)
    if response.status_code == 403:
        raise ValueError("Floor check needs full history. Omit --probe-floor on Free.")
    body = response.json()
    if response.status_code != 400 or body.get("error_code") != "range_before_coverage":
        raise ValueError("No archive floor returned by candle endpoint")
    match = re.search(r"available from (\d{4}-\d\d-\d\d \d\d:\d\d UTC)", body["error"])
    if not match:
        raise ValueError("Could not read the archive floor")
    proof = dict(utc=match[1], code=body["error_code"], status=response.status_code)
    write_json(cached, proof)
    return dict(proof, requests=1)


def archive_rows(client, coin, start, end):
    # At most 10,000 minutes per request, also for multi-month exports.
    span = 10_000 * MINUTE
    path = f"/v1/hyperliquid/candles/{coin}"
    for left in range(start, end, span):
        right = min(left + span, end)
        params = dict(start=left, end=right - 1, interval="1m", limit=10_000)
        page = client.get(path, params, kind="candles")
        rows, meta = page["data"], page["meta"]
        if (not isinstance(rows, list) or meta["count"] != len(rows) or
                meta["symbol"] != coin or meta["venue"] != "hyperliquid"):
            raise ValueError("Unexpected one-minute candle page")
        # The endpoint can advertise another page at exactly the limit. Stop
        # only if every requested minute is present once and in order.
        if meta["has_more"] is True:
            if (not meta.get("next_cursor") or len(rows) != 10_000 or
                    [minute_ms(r["timestamp"]) for r in rows] != list(range(left, right, MINUTE))):
                raise ValueError("Incomplete one-minute candle page")
        elif meta["has_more"] is not False or meta.get("next_cursor"):
            raise ValueError("Inconsistent pagination metadata")
        for row in rows:
            stamp = minute_ms(row["timestamp"])
            if left <= stamp < right:
                yield stamp, row


def validated(rows, start, end):
    previous = None
    for stamp, row in rows:
        result = candle(stamp, [row[k] for k in COLUMNS[1:]])
        if not start <= stamp < end:
            continue
        if previous is not None and stamp <= previous:
            raise ValueError("Timestamps must be unique and strictly ascending")
        previous = stamp
        yield result
    if previous is None:
        raise ValueError("No candles in this window")


def export(client, coin, symbol, start, end, directory=DATA, probe_floor=False) -> dict:
    check_jesse()
    from jesse.services.custom_candle_import import normalize_custom_symbol, scan_custom_candle_csv

    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_]*", coin):
        raise ValueError("Expected a core perpetual coin, e.g. BTC")
    symbol = normalize_custom_symbol(symbol)
    if start >= end or start % MINUTE or end % MINUTE:
        raise ValueError("Expected increasing, minute-aligned dates")
    minutes = (end - start) // MINUTE
    name = f"{symbol}_1m_jesse.csv"
    summary_path = directory / ("summary_full.json" if end-start > 29*oxa.DAY_MS else "summary.json")
    directory.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=directory) as stage:
        target = Path(stage) / name
        with target.open("w", encoding="utf-8", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(COLUMNS)
            rows = archive_rows(client, coin, start, end)
            writer.writerows(validated(rows, start, end))
        with target.open("rb") as source:
            # A no-op consumer makes the scanner release each validated batch.
            scan = scan_custom_candle_csv(source, "unix_ms", consume_batch=lambda batch: None)
        if not scan["valid"]:
            raise ValueError(f"Jesse rejected the CSV: {scan['errors']}")
        sha = digest(target)
        usage = dict(pages=client.requests, credits_from_empty_cache=client.credits,
                     requests=client.fetched, cache_hits=client.cache_hits,
                     fresh_credits=client.fresh_credits)
        summary = dict(coin=coin, symbol=symbol, exchange=EXCHANGE, interval="1m",
                       start_ms=start, end_exclusive_ms=end, start=oxa.iso(start),
                       end_exclusive=oxa.iso(end), expected_minutes=minutes,
                       rows=scan["row_count"], missing_minutes=minutes-scan["row_count"],
                       csv=name, csv_sha256=sha, jesse_version=version("jesse"),
                       jesse_scan=scan, usage=usage)
        if probe_floor:
            summary["archive_floor"] = coverage_floor(client, coin)
        if client.cache_hits == 0:
            summary["cold_run"] = usage
        elif summary_path.exists():
            old = json.loads(summary_path.read_text(encoding="utf-8"))
            same = ("coin", "symbol", "start_ms", "end_exclusive_ms", "csv_sha256")
            if all(old[k] == summary[k] for k in same) and "cold_run" in old:
                summary["cold_run"] = old["cold_run"]
        staged = Path(stage) / summary_path.name
        write_json(staged, summary)
        target.replace(directory / name)
        staged.replace(summary_path)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coin", default="BTC", help="Core coin, exact exchange spelling")
    parser.add_argument("--symbol", help="Jesse pair (default: COIN-USD)")
    parser.add_argument("--start", help="YYYY-MM-DD UTC, default 29 days before end")
    parser.add_argument("--end", help="YYYY-MM-DD UTC, exclusive, default today")
    parser.add_argument("--probe-floor", action="store_true",
                        help="Read the archive cutoff from a pre-launch request (paid key only)")
    args = parser.parse_args()
    start, end = oxa.window(end=args.end)
    if args.start is not None:
        start = oxa.window(end=args.start)[1]
    client = oxa.Client()
    result = export(client, args.coin, args.symbol if args.symbol is not None else f"{args.coin}-USD",
                    start, end, probe_floor=args.probe_floor or end - start > 29 * oxa.DAY_MS)
    print(f"{result['csv']}: {result['rows']:,} rows, {result['missing_minutes']:,} missing minutes")
    print(client.receipt())


if __name__ == "__main__":
    main()
