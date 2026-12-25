"""Offline checks of the pricing and funding arithmetic. No key needed."""
import numpy as np
import pandas as pd

import study

H = study.HOUR


def book(mid, t=0, size=100.0):
    return dict(t=t, mid=mid,
                bids=(np.array([mid - 0.5, mid - 1.5]), np.array([size, 2 * size])),
                asks=(np.array([mid + 0.5, mid + 1.5]), np.array([size, 2 * size])))


def funding(hours, hl=0.02, lighter=0.005):
    return pd.DataFrame({"hl_cash": hl, "lt_cash": lighter}, index=np.arange(0, hours * H, H))


def test_vwap_walks_levels_and_refuses_shallow_books():
    side = (np.array([100.0, 101.0]), np.array([1.0, 3.0]))
    assert study.vwap(side, 1.0) == 100.0
    assert study.vwap(side, 2.0) == 100.5
    assert study.vwap(side, 3.0) == (100 + 2 * 101) / 3
    assert study.vwap(side, 3.1) is None


def test_direction_shorts_the_venue_whose_longs_paid_more():
    assert study.direction(funding(48), 30 * H + 5) == "hyperliquid"
    assert study.direction(funding(48, hl=-0.02), 30 * H + 5) == "lighter"


def test_direction_ignores_settlements_after_entry():
    frame = funding(72)
    frame.loc[31 * H:, "hl_cash"] = -100.0
    assert study.direction(frame, 30 * H + 5) == "hyperliquid"


def test_only_settlements_inside_the_hold_are_paid():
    got = study.held_funding(funding(72), 24 * H + 300_000, 48 * H + 300_000, "hyperliquid")
    assert np.isclose(got, 24 * 0.015)
    assert np.isclose(study.held_funding(funding(72), 24 * H + 1, 48 * H + 1, "lighter"), -24 * 0.015)


def test_missing_settlement_is_not_filled_in():
    frame = funding(72)
    frame.loc[30 * H, "lt_cash"] = np.nan
    assert study.held_funding(frame, 24 * H + 1, 48 * H + 1, "hyperliquid") is None


def test_trade_adds_up():
    entry = {"hyperliquid": book(101, 24 * H + 1), "lighter": book(100, 24 * H + 1)}
    exit_ = {"hyperliquid": book(110, 48 * H + 1), "lighter": book(110, 48 * H + 1)}
    out = study.trade(entry, exit_, funding(72), "hyperliquid", 1005.0)   # qty 10
    # short Hyperliquid 100.5 -> 110.5, long Lighter 100.5 -> 109.5: price PnL -1 per unit
    assert np.isclose(out["funding_bps"] + out["gap_bps"] + out["book_bps"], out["gross_bps"])
    assert np.isclose(out["gap_bps"], 1 / 100.5 * 1e4)        # gap closed from 1 to 0
    assert np.isclose(out["book_bps"], -2 / 100.5 * 1e4)      # four half spreads of 0.5
    assert np.isclose(out["funding_bps"], 24 * 0.015 / 100.5 * 1e4)
    assert np.isclose(out["hl_turn"], (100.5 + 110.5) / 100.5)
    net = study.net(pd.DataFrame([out]), 4.5, 1.0)[0]
    assert np.isclose(net, out["gross_bps"] - 4.5 * out["hl_turn"] - out["lt_turn"])


def test_breakeven_is_the_first_hold_that_stays_positive():
    assert study.breakeven_hold([(1, -2), (2, 1), (3, -1), (4, 1), (5, 2)]) == 4
    assert study.breakeven_hold([(1, -2), (2, -1)]) is None


def test_same_entries_keeps_only_entries_priced_at_every_hold():
    rows = [dict(coin="BTC", day=d, t=d * study.DAY, hold=h, gross_bps=float(h + d), hl_turn=0.0, lt_turn=0.0)
            for d in range(20) for h in study.REPORT_HOLDS if not (d == 0 and h == 60)]
    out = study.same_entries(pd.DataFrame(rows))
    assert out["entries"] == 19 and out["first_entry"] == "1970-01-02"
    assert [s["mean"] for s in out["steps"]] == [6.0, 23.0, 30.0]


def test_delayed_exit_waits_for_the_next_stored_pair(monkeypatch):
    monkeypatch.setattr(study, "COINS", ["BTC"])
    monkeypatch.setattr(study, "START", 24 * H)
    monkeypatch.setattr(study, "END", 96 * H)
    pair = lambda t: {"hyperliquid": book(100, t), "lighter": book(100, t)}
    books = {("BTC", 24 * H + 300_000): pair(24 * H + 300_000),
             ("BTC", 60 * H + 300_000): pair(60 * H + 300_000)}   # 48 h exit missing, 60 h present
    kwargs = dict(sizes=[1_000], offset=300_000)
    plain, skipped = study.trades({"BTC": funding(96)}, books, [1], **kwargs)
    assert plain.empty and skipped[(1, 1_000, "no_exit_book")] == 1
    late, _ = study.trades({"BTC": funding(96)}, books, [1], delay_exit=True, **kwargs)
    assert np.isclose(late.funding_bps[0], 36 * 0.015 / 100 * 1e4)


def test_settlements_are_paid_hour_by_hour():
    frame = pd.DataFrame({"hl_cash": np.arange(72.0), "lt_cash": 0.0}, index=np.arange(72) * H)
    assert study.held_funding(frame, 24 * H + 1, 27 * H + 1, "hyperliquid") == 25 + 26 + 27
