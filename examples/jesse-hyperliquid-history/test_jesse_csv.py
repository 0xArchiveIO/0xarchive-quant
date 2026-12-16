"""Synthetic contract tests only. No network calls, credentials or services."""
import csv
from decimal import Decimal

import pytest

from jesse_csv import MINUTE, archive_rows, candle, export, minute_ms, validated
from native_limit import compare

START = 1_735_689_600_000
ROW = dict(open=10, close=11, high=12, low=9, volume=3)


class Page:
    requests = fetched = credits = fresh_credits = 1
    cache_hits = 0

    def __init__(self, rows, more=False):
        self.rows = rows
        self.more = more

    def get(self, path, params, kind):
        assert path == "/v1/hyperliquid/candles/BTC" and kind == "candles"
        assert params["start"] == START and params["end"] == START + 3*MINUTE - 1
        return dict(data=self.rows, meta=dict(count=len(self.rows), venue="hyperliquid",
                    symbol="BTC", has_more=self.more, next_cursor="x" if self.more else None))


def sample(minute, **changes):
    return dict(ROW, timestamp=f"2025-01-01T00:{minute:02d}:00Z", **changes)


def save(directory, rows, symbol="BTC-USD"):
    return export(Page(rows), "BTC", symbol, START, START + 3*MINUTE, directory)


def test_jesse_column_order_ms_half_open_and_gap(tmp_path):
    result = save(tmp_path, [sample(0), sample(2), sample(3)])
    assert result["jesse_scan"]["valid"]
    assert result["missing_minutes"] == result["jesse_scan"]["missing_minutes"] == 1
    with (tmp_path / "BTC-USD_1m_jesse.csv").open(encoding="utf-8") as stream:
        header, a, b = csv.reader(stream)
    assert header == ["timestamp", "open", "close", "high", "low", "volume"]
    assert list(map(float, a)) == [START, 10, 11, 12, 9, 3]
    assert int(b[0]) == START + 2*MINUTE


def test_half_open_both_edges():
    rows = [(START + i*MINUTE, ROW) for i in (-1, 0, 1, 2)]
    assert [r[0] for r in validated(rows, START, START+2*MINUTE)] == [START, START+MINUTE]


@pytest.mark.parametrize("stamp", [START // 1000, START+1, START/1000, True])
def test_unit_and_boundary(stamp):
    with pytest.raises(ValueError, match="milliseconds"):
        candle(stamp, list(ROW.values()))


@pytest.mark.parametrize("value", ["2025-01-01T00:00:01Z", "2025-01-01T00:00:00.000001Z",
                                   "2025-01-01T00:00:00"])
def test_wire_minute(value):
    with pytest.raises(ValueError):
        minute_ms(value)


@pytest.mark.parametrize("rows", [[], [sample(1), sample(1)], [sample(1), sample(0)],
    [sample(0), sample(2, high=10)], [sample(0, low=11)], [sample(1, open=0)],
    [sample(1, close="NaN")], [sample(1, low=float("inf"))], [sample(1, volume=-1)],
    [sample(1, volume=None)], [sample(1, close="")], [sample(0, open=True)]])
def test_reject_before_publishing(tmp_path, rows):
    with pytest.raises(ValueError):
        save(tmp_path, rows)
    assert not list(tmp_path.iterdir())


def test_preserve_previous_publication(tmp_path):
    save(tmp_path, [sample(0, volume=0)])
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    with pytest.raises(ValueError):
        save(tmp_path, [sample(0), sample(1, low=20)])
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_pair_required(tmp_path):
    with pytest.raises(ValueError):
        save(tmp_path, [sample(0)], "../BTC")


def test_unexpected_more_pages():
    with pytest.raises(ValueError, match="Incomplete"):
        list(archive_rows(Page([sample(0)], more=True), "BTC", START, START+3*MINUTE))


def test_full_grid_with_terminal_cursor():
    from datetime import datetime, timezone

    end = START + 10_000*MINUTE
    rows = [dict(timestamp=datetime.fromtimestamp(t/1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
            for t in range(START, end, MINUTE)]

    class Full:
        def get(self, path, params, kind):
            assert params["end"] == end-1
            return dict(data=rows, meta=dict(count=len(rows), venue="hyperliquid", symbol="BTC",
                                            has_more=True, next_cursor=str(end-MINUTE)))

    assert len(list(archive_rows(Full(), "BTC", START, end))) == 10_000
    rows[-1] = rows[-2]
    with pytest.raises(ValueError, match="Incomplete"):
        list(archive_rows(Full(), "BTC", START, end))


def test_overlap_compares_fields_and_counts_holes_on_both_sides():
    prices = tuple(map(Decimal, [10, 11, 12, 9]))
    minute = (prices, 3, 2)
    times = [START + i*MINUTE for i in range(6)]
    a, b, c, d, _, end = times
    archive = {a: minute, b: minute, c: minute}
    native = {a: (prices, 3+1e-12, 2), b: (prices[::-1], 4, 1), d: minute}
    result = compare(archive, native, a, end)
    assert result["matched"] == result["mismatched"] == 1
    assert result["missing_native_only"] == result["missing_archive_only"] == result["missing_both"] == 1
    assert result["ohlc_mismatches"] == result["volume_mismatches"] == result["trade_count_mismatches"] == 1
