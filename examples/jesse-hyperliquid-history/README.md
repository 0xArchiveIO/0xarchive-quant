# Backtest Hyperliquid in Jesse with more than 5,000 candles

[Jesse](https://jesse.trade) trades Hyperliquid live but cannot backtest it, because Hyperliquid's API keeps only the latest 5,000 candles of each interval: about 3.5 days of one-minute candles. `jesse_csv.py` writes Hyperliquid one-minute candles from the [0xArchive API](https://0xarchive.io/data-types/candles) in the CSV format Jesse's own **Custom Data** import reads. For November 17 to December 15, 2026 (UTC), it wrote 41,750 BTC candles, 29 days. Jesse 3.7.5's own CSV check accepted every row, and an unmodified Jesse backtest ran on the file. On a paid key, the same script exports every minute from March 22, 2025.

<img alt="Top: Hyperliquid's API returned 5,000 one-minute BTC candles, the last 3.5 days; the Jesse CSV covers all 29 days from November 17 to December 15, 2026, with 41,750 candles and 10 missing minutes. Bottom: equity of a toy Jesse EMA 50/200 strategy on that CSV" src="backtest_window.png" width="560">

## Run it

```bash
git clone https://github.com/0xArchiveIO/0xarchive-quant
cd 0xarchive-quant/examples/jesse-hyperliquid-history
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://0xarchive.io/signup
python jesse_csv.py
```

That writes `data/BTC-USD_1m_jesse.csv`, the 29 whole UTC days before today, and `data/summary.json`. An identical rerun reads `data/cache` and makes no API requests.

**Into the Jesse dashboard:** open **Import Candles**, click **Manage**, then **Import CSV**. Pick the file, set the symbol to `BTC-USD` and preview it, then confirm. The exchange is `Custom Data`. Before a backtest, set the session's **Simulation Model**, **Trading Fee** and **Annualization** for Hyperliquid perps, since a custom source has none of its own ([Jesse: importing data](https://docs.jesse.trade/docs/traditional-markets/importing-data)).

**From Python:** `backtest_jesse.py` loads the same CSV and runs it through Jesse's research `backtest()` function with a toy strategy, no database needed:

```bash
python native_limit.py    # what Hyperliquid's own API returns today
python backtest_jesse.py  # writes data/backtest_window.png
```

## Longer history

Free keys read the most recent 30 days, measured to the second, and after an account's first 30 days they also cannot read today. Build and above read the full retained archive ([pricing](https://0xarchive.io/pricing)). One-minute candles start March 22, 2025 at 12:00 UTC:

```bash
python jesse_csv.py --start 2025-04-01 --end 2026-12-01
python backtest_jesse.py --full
```

That run wrote 876,596 candles, April 1, 2025 to November 30, 2026, with 364 minutes that had no candle, for about 88 credits. Jesse's check accepted every row and the backtest ran across the whole file. Its numbers are in `summary_full.json`.

<img alt="Equity of a toy Jesse EMA 50/200 strategy on 876,596 one-minute Hyperliquid BTC candles, April 2025 to November 2026: it ends near $11,068 from $10,000" src="backtest_full.png" width="560">

## Options

- `--coin`: Hyperliquid core perp, spelled as the exchange spells it. Default `BTC`.
- `--symbol`: the Jesse pair name. Default `<COIN>-USD`.
- `--start`, `--end`: UTC dates, `YYYY-MM-DD`, end exclusive. The default is the 29 days before today.
- `--probe-floor`: ask the API where one-minute history starts. Paid keys only, because the request reaches past 30 days.

## What the file holds

Jesse's Custom Data format: a header row, then one row per minute with `timestamp,open,close,high,low,volume`. Timestamps are Unix milliseconds at the minute's open (UTC). Volume is in BTC. A minute with no candle in the archive has no row, and Jesse keeps it as a gap; nothing is filled in. Before writing, the script checks Jesse's rules: every timestamp on a minute boundary, strictly ascending with no duplicates, prices positive with `high` and `low` bounding the other two, and no blanks. If any row fails, it writes nothing. The run also passes the file through Jesse's own CSV scanner (`jesse.services.custom_candle_import`), without a database, and records the result.

## Checked against Hyperliquid

`native_limit.py` asks Hyperliquid's public API for 30 days of BTC one-minute candles. On December 16, 2026 it returned 5,000 candles, starting December 13 at 08:29 UTC. For the 3,811 finished minutes both sources had, from then until the CSV ended at 00:00 UTC December 16:

- trade counts matched in every minute, and volumes agreed within one billionth of a BTC;
- 17 minutes differed on at least one price: 3 opens, 4 closes, 6 highs and 7 lows. The largest gap was $13, on the high of December 15 at 18:06 UTC.

Jesse 3.7.5 lists Hyperliquid Perpetual for live trading only, and Custom Data for backtesting (`jesse/info.py`). Its Hyperliquid import driver notes the 5,000-candle limit.

## What it costs

The default run requested 5 API pages from an empty cache, about 5 credits: one-minute candles cost 1 credit per 10,000 rows ([credits](https://docs.0xarchive.io/credits)). Hyperliquid's API needs no key. The Free plan includes 50,000 credits a month.

## Notes

- The strategy in `backtest_jesse.py` is a toy: a 1-hour EMA 50/200 crossover, half the balance per entry, a 0.045% fee per side (Hyperliquid's base taker rate) and no funding or slippage. Over the 29-day default window it made one trade. It shows that the data runs through Jesse, not that the strategy works.
- These are trade-built candles from 0xArchive, not the candles Hyperliquid serves. Where both exist they can differ on a price, as above.
- For funding, order books and other Hyperliquid data, see this repo's [backtest skill](../../) and the [0xArchive examples](https://github.com/0xArchiveIO/examples).

## More

- [hyperliquid-backtest](../hyperliquid-backtest/): fill a strategy's orders against stored 20-level L2 books
- [Backtest Hyperliquid in Freqtrade, NautilusTrader or Jesse](https://docs.0xarchive.io/recipes/backtest-hyperliquid-freqtrade-nautilus-jesse) shows what each tool can download by itself and what our scripts add.
- [Candle data](https://0xarchive.io/data-types/candles) and [API reference](https://docs.0xarchive.io)
- [Jesse documentation](https://docs.jesse.trade)

The code is MIT licensed ([LICENSE](../../LICENSE)). Data you pull from the API is covered by the
[0xArchive Data License](https://0xarchive.io/policies/data-license); keep raw pages and CSVs local.
