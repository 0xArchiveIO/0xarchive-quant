# Backtest Hyperliquid BTC with simulated L2 order book fills, slippage and fees

On 342 simulated BTC fills, P&L was -$8,571.25 at mid, -$9,207.12 walking the visible book and -$16,898.19 after modeled taker fees. The test covers November 7 through December 5, 2026 (UTC), with the final mark at December 6 00:00 UTC. The script runs one toy strategy on Hyperliquid core perps, filling each order against a stored 20-level L2 snapshot from 0xArchive. It is a template for [backtesting with historical market data](https://0xarchive.io/resources/comparisons/market-data-apis-for-backtesting), not a strategy.

![Cumulative marked P&L of a toy Hyperliquid BTC backtest on simulated L2 fills, November 7 through December 5, 2026 UTC: -$8,571 with mid-price fills, -$9,207 walking the book and -$16,898 after an assumed 4.5 bps taker fee, on the same 342 orders](output/execution_equity.png)

The same 171 entries and 171 exits run under all three fill models. Fees came to $7,691.07. Average cost per fill was 0.102 bps half-spread, 0.271 bps depth slippage and 4.500 bps fee.

## Run it

```bash
git clone https://github.com/0xArchiveIO/0xarchive-quant
cd 0xarchive-quant/examples/hyperliquid-backtest
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://0xarchive.io/signup
python backtest.py
```

It writes three charts and `summary.json` to `output/`. An identical rerun reads data/cache and makes no API requests.

## Options

```bash
python backtest.py --days 7 --notional-usd 100000
python backtest.py --fee-bps 4 --max-book-requests 100
python backtest.py --days 5
```

- `--notional-usd`: target entry size at the book mid. Default 50,000.
- `--fee-bps`: the script's assumed taker fee, in bps of walked notional per simulated fill. Default 4.5, Hyperliquid's base Tier 0 perp taker rate. Set the rate that applies to your account ([fee tool](https://0xarchive.io/tools/hyperliquid-fees)).
- `--max-book-requests`: maximum attempted book lookups, cached or fresh, 1 to 1,499. Default 600. Past the cap, the simulation ends at that decision.
- `--days`: 1 to 30, default 29. Free keys read the most recent 30 days, measured to the second, and after an account's first 30 days they also cannot read today. On Free, use 29 or fewer with `--end` unset. Build and above read the full retained archive; this script reads at most 30 days per run.
- `--end`: exclusive UTC end date, `YYYY-MM-DD`; the window stops at 00:00 UTC that day. Default today. Dated windows need a Build key once they fall outside the rolling 30 days.

To test your own signal, replace `momentum_targets()` with a causal rule returning 0 (flat) or 1 (long) per decision minute. The default goes long at each UTC hour when the just-closed 1-minute close is above the close an hour earlier.

## What you get

`summary.json` holds the P&L figures, fees, cost per fill by component, skipped orders, candle counts, snapshot delay and a depth sweep by order size.

![Median Hyperliquid BTC depth slippage beyond the best quote by order size across 8 stored books: 0 bps through $250k, and 1.15 bps for buys and 1.56 bps for sells at $5M, where 4 of 8 books filled each side](output/slippage_vs_order_size.png)

The sweep walks eight books selected at evenly spaced indices among usable execution lookups. Through $250,000, median depth slippage was 0 bps on both sides. At $5M, only 4 of 8 books filled each side; medians count only books that filled the full size.

`output/trade_cost_bps.png` is a box plot of cost per fill by component.

## What it costs

The default run requests 347 API pages, about 347 credits from an empty cache. 342 of them are single-snapshot order book lookups; the rest are candle pages. Book history costs 1 credit per 1,000 rows, candles 1 per 10,000 rows, minimum 1 per request. The Free plan includes 50,000 credits a month. [Credits explained](https://docs.0xarchive.io/credits).

## Notes on the data

- Fills are simulated, not recorded executions. Each order walks the visible levels of one stored L2 snapshot using `px` and `sz`.
- The strategy produced 695 hourly targets. The script requests book history only when a target differs from the current position and a full execution minute remains before the end, subject to the lookup cap: 342 lookups in this run. Each uses `limit=1` and `depth=20`, from the decision minute's start to one millisecond before the next minute (API range ends are inclusive). It checks that the snapshot falls inside that minute and never uses a later one. Snapshots came 10 to 500 ms after the decision instant, median 500 ms.
- All usable snapshots had 20 bids and 20 asks. Every attempted order filled in the model: entries target $50,000 at mid; exits sell the open BTC quantity.
- 41,745 minutes had usable 1-minute closes; the other 15 were absent from the response. A returned null or non-numeric close is counted separately from an absent minute, and duplicate candles with conflicting closes stop the run; neither occurred. `timestamp` is the candle start, so decisions and marks use the close one minute later.
- P&L marks the open position at each 1-minute close; when flat it is cash only. The final P&L uses the close of the candle ending at `effective_end`, here the window end, December 6 00:00 UTC. If that close is missing while a position is open, the figures come from the last valid mark at `last_mark_time`, and `open_position_without_final_close` is true. The run ended flat.
- The fee is one flat assumed rate on walked notional. Volume tiers, staking and referral discounts are not modeled.
- The model leaves out funding, lot-size rounding, queue position, latency, market reaction, margin and partial fills. An order the visible levels cannot fill is skipped; none were.
- History: Hyperliquid order book data starts April 15, 2023, and this script also needs 1-minute candles for the same window. Free keys read the most recent 30 days. [Build and above](https://0xarchive.io/pricing) read the full retained archive.

## More

- [Market data APIs for backtesting](https://0xarchive.io/resources/comparisons/market-data-apis-for-backtesting)
- [The 0xArchive backtest engine](../../) in this repo: a deterministic engine for strategy research across many markets
- [Hyperliquid data on 0xArchive](https://0xarchive.io/hyperliquid) and the [REST API](https://0xarchive.io/rest-api)
- [API reference](https://docs.0xarchive.io)
- Python SDK: `pip install oxarchive` ([sdk-python](https://github.com/0xArchiveIO/sdk-python))
- [More 0xArchive examples](https://github.com/0xArchiveIO/examples)

The code is MIT licensed ([LICENSE](../../LICENSE)). Data you pull from the API is covered by the
[0xArchive Data License](https://0xarchive.io/policies/data-license); keep raw pages and CSVs local.
