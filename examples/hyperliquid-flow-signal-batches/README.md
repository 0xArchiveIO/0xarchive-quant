# Check a Hyperliquid flow signal once per timestamp, not after every trade

When several Hyperliquid trades share one execution millisecond, a flow trigger that checks after every trade can fire or re-arm before it has applied all of them, and the order of those trades can change its signals at that time or later. This example runs one trigger on a day of archived BTC perp trades two ways: after every trade, and once per millisecond. On December 16, 2026 (UTC), 648,873 trades fell into 197,827 execution timestamps. At $1M of 60-second net taker flow, the per-trade check fired 514 times and the once-per-timestamp check 492 times. 23 per-trade signals (4.5%) had no same-side signal at that timestamp's close. Shuffling the trades inside each timestamp changed the sequence of per-trade signals in 172 of 200 trials and of grouped signals in none.

<img alt="Hyperliquid BTC, December 16, 2026 UTC, 60-second net taker flow. Top: per-trade signals with no same-side grouped signal: 23 (4.5%) at $1M, 8 (2.5%) at $2M, 2 (1.0%) at $3M, 1 (0.8%) at $5M. Bottom: shuffling trades inside each timestamp changed the per-trade signal sequence in 172, 163, 15 and 7 of 200 trials; the grouped sequence changed in none" src="signals_vs_blocks.png" width="560">

## The two checks

[kleithegreat/moneymachine#19](https://github.com/kleithegreat/moneymachine/pull/19) reported the case: one batch of fills holding a $3.1M taker buy and a $3.1M taker sell raised a buy when read fill by fill, and nothing in the other order. The fix there was to apply the whole batch, then decide once.

`run_replay.py` computes 60-second net taker flow: price times size in USD, added for a taker buy and subtracted for a taker sell, over trades in `(t - 60 s, t]`. It then checks it two ways:

- **Per trade:** add each trade in API row order and check after each one.
- **Grouped:** add every trade that shares one execution millisecond, then check once.

When armed, the trigger fires BUY at net flow of +T or more and SELL at -T or less. Either signal disarms it, and it re-arms at a check where the absolute net flow is below T/2. API row order inside a millisecond is not a measured execution or delivery order, so the grouped check is the one that does not depend on it.

| Threshold | Per trade | Grouped | No grouped match |
|---:|---:|---:|---:|
| $1M | 514 | 492 | 23 (4.5%) |
| $2M | 318 | 311 | 8 (2.5%) |
| $3M | 209 | 208 | 2 (1.0%) |
| $5M | 123 | 122 | 1 (0.8%) |

A per-trade signal matches when the grouped check fires the same side at the same millisecond. Of the unmatched ones, one at each threshold came from a timestamp whose net flow closed short of T on the signaled side. The other 22, 7, 1 and 0 still met T at the close, but the per-trade check had re-armed on a dip below T/2 that it saw partway through a timestamp and no timestamp close showed. In no case did the two checks fire opposite sides at the same millisecond.

## One timestamp, two answers

<img alt="One Hyperliquid BTC timestamp group, 16:20:24.782 UTC on December 16, 2026, 40 trades. 60-second net taker flow was $1,846,718 before the group, $2,013,268 after 38 trades, when the per-trade check fired BUY, and $1,995,036 after all 40, below the $2M threshold, so the grouped check gave no signal" src="example_block.png" width="560">

At 16:20:24.782 UTC, 60-second net taker flow was +$1,846,718 before the timestamp's 40 trades. After 38 of them it reached +$2,013,268 and the per-trade check fired BUY at $2M. After all 40 it was +$1,995,036, and the grouped check gave no signal. The script picks the example by a fixed rule, also recorded in `summary.json`. It considers per-trade signals whose timestamp closed short or fired the other side, with at least two trades up to the trigger and two after it, and skips cases where exactly one earlier trade is left in the 60-second window. It prefers a group whose absolute net flow was below T just before its first trade, then the threshold nearest $3M (the lower on a tie), then the largest traded notional in the group, then the earliest time and trade.

## Timestamps and blocks

The archive stores each trade's execution time in milliseconds, not the moment a live client received it. The replay groups trades by that millisecond as a stand-in for a Hyperliquid block, and stamps each grouped decision with the group's execution time, not a time a live client could have acted. In two sampled minutes of the first UTC hour (00:30 and 00:56), all 291 trade timestamps matched exactly one block number on the [order book diff route](https://docs.0xarchive.io/rest-api/order-books), and the 1,402 blocks seen there mapped one to one onto milliseconds. The rest of the day was not checked this way.

`tx_hash` does not group trades: 97,119 trades (15%) carry an all-zero hash, spread over 37,727 different timestamps.

## Page boundaries

Cursor pages end after a row count, not at a timestamp boundary. At 1,000 rows a page, 901 timestamp groups spanned two pages and one spanned three. Checking at every page end as well as at group ends produced 3, 3, 1 and 0 extra signals at $1M, $2M, $3M and $5M. `flow_signal.py` keeps a timestamp open until a later timestamp or the end of the input arrives, and a test cuts the same ordered rows across pages to show the grouped signals do not change.

## Run it

```bash
git clone https://github.com/0xArchiveIO/0xarchive-quant
cd 0xarchive-quant/examples/hyperliquid-flow-signal-batches
python -m pip install -r requirements.txt  # Python 3.10+
python -m pytest -q                         # offline, no key
export OXARCHIVE_API_KEY=0xa_your_api_key   # free: 0xarchive.io/signup
python run_replay.py
```

By default that requests yesterday (UTC). The replay first needs trades in at least two different minutes of the first UTC hour and must pass the sampled block and page checks. A successful run writes `data/summary.json` and `data/signals_vs_blocks.png`, plus `data/example_block.png` when an example qualifies. Run one replay at a time in a folder. The files next to this README are from December 16, 2026; to request that day, run `python run_replay.py --end 2026-12-17`. Both checks start armed with no prior flow at 00:00 UTC, so the counts describe a fresh start, not a detector that has been running.

The tests cover the cases from the pull request with this script's flow-only trigger at $3M: with a $3.1M buy and a $3.1M or $6.5M sell in one timestamp, the per-trade check fires BUY when the buy comes first and SELL when the sell comes first, while the grouped check gives no signal for the equal amounts and SELL for the larger sale, in either order.

## Options

- `--symbol`: uppercase Hyperliquid core perp symbol. Default `BTC`.
- `--days`, `--end`: 1 to 30 whole UTC days ending at `--end` (exclusive, `YYYY-MM-DD`). Default 1 day ending today.
- `--thresholds`: positive whole USD levels. Default `1000000 2000000 3000000 5000000`.
- `--shuffles`: shuffle trials, seed 19. Default 200.
- `--page-limit`: rows per page for the main trade query. Default 1,000.

## What it costs

For December 16, 2026 the replay read 1,297,746 trade rows, two per trade, on 1,298 pages; with the sampled checks it read 1,407 pages, about 1,456 credits from an empty cache. The trade and L2 order book diff requests here cost 1 credit per 1,000 rows, rounded up per request with a minimum of 1 ([credits](https://docs.0xarchive.io/credits)), so the total depends on the rows each day returns. Before each page, the script stops if the estimated total, counting cached pages and a full next page, would pass 2,500 credits; pages already fetched still count. Rerunning the same dates and settings with a complete cache in `data/cache` made no API requests. A key is still required, and the default date moves at 00:00 UTC.

The Free plan includes 50,000 credits a month. Free keys read the most recent 30 days, measured to the second, and after an account's first 30 days they cannot read today. Build and above read the full retained archive.

## Notes

- Each trade comes as two rows, buyer and seller, sharing `trade_id`. The script counts the trade once, takes its direction from the taker row (`crossed=true`) and stops on a pair that does not match on time, price, size and opposite sides.
- Counts cover the rows the API returned for the requested window; the replay does not separately prove the archive has no gap in it.
- Summing signed flow before checking removes the order dependence for this trigger. A different detector needs its own order and reset tests. These numbers describe one market, one UTC day and four thresholds.

## More

- [hyperliquid-backtest](../hyperliquid-backtest/): fill a strategy's orders against stored 20-level books
- [hyperliquid-queue-replay](../hyperliquid-queue-replay/): follow one order through the queue with L4 data
- [Trade data](https://0xarchive.io/data-types/trades) and [API reference](https://docs.0xarchive.io)

The code is MIT licensed ([LICENSE](../../LICENSE)). Data you pull from the API is covered by the
[0xArchive Data License](https://0xarchive.io/policies/data-license); keep raw pages local.
