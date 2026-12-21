# Test NautilusTrader's late-trade fill on Hyperliquid data

NautilusTrader issue [#6000](https://github.com/nautechsystems/nautilus_trader/issues/6000) reports that when a trade arrives after the book update for the same execution, the backtest engine can count that volume out of the queue twice and fill a resting order that should not fill. This notebook rebuilds the Hyperliquid BTC order book from 0xArchive's L4 data and replays single executions in NautilusTrader as an L2 level update plus a trade tick, with the trade arriving before or after the update.

On NautilusTrader 2.0.0rc11, a 0.05335 BTC post-only test order filled in full when the book update arrived 1 ms or 69 ms before the trade, and did not fill in the three trade-first cases. On 1.231.0 it did not fill in any of the five. On 2.0.0rc11 with a 69 ms gap, all 51 executions in one hour that met the replay condition filled their test order when the book update arrived first, and none did when the trade arrived first.

<img alt="NautilusTrader 2.0.0rc11, test order 0.05335 BTC, arrival gap 69 ms. Trade first: the queue ahead goes from 1.13288 to 0.10670 BTC and nothing fills. Book update first: the queue goes to 0.10670, then the trade is subtracted again to -0.91948 and the whole 0.05335 BTC order fills" src="timeline.png" width="560">

*Hyperliquid BTC, block 1,264,637,671, December 20, 2026 at 12:06:44.185 UTC. The queue line applies the calculation described in issue #6000 to the displayed sizes; the fill sizes are NautilusTrader's own output.*

## The execution

At 12:06:44.185 UTC on December 20, 2026, a taker bought 1.02618 BTC on the Hyperliquid BTC perpetual at 46,499 USDC and took the ask level at that price from 1.13288 BTC to 0.10670 BTC. The notebook uses an execution only when the archive's trade rows and L4 book diffs agree:

1. the two fill rows agree on block, price, size and exchange time, with one taker and one maker on opposite sides;
2. in that block, the maker's order shrinks by exactly the trade size in the L4 diffs;
3. no other L4 event or maker fill changes that side and price in the block;
4. the level held more than the trade before the block;
5. the level left after the trade is smaller than the trade, so subtracting the trade a second time goes past the back of the queue.

Of the 51 executions in the hour that pass all five steps, this one has the largest overshoot (trade size minus the level left after it). The test order is a post-only sell at 46,499, modeled as resting behind all 1.13288 BTC displayed. Counting the 1.02618 BTC trade once leaves 0.10670 BTC ahead of it, so the expected fill is zero. Its size follows a fixed rule: the overshoot rounded up to a lot (0.00001 BTC), capped at half the level left after the trade rounded down to a lot, and never below one lot. That rule uses the execution's outcome to build the test; it is not a trading rule.

## Five arrival sequences

Both events keep the same exchange time. Only the time NautilusTrader receives them changes.

<img alt="Simulated fill by arrival order, test order 0.05335 BTC. 2.0.0rc11: 0 for trade first with a 1 ms or 69 ms gap, 0.05335 for book first with a 1 ms or 69 ms gap, 0 for same arrival time with the trade first. 1.231.0: 0 in all five" src="filled_by_order.png" width="560">

| Arrival sequence | Filled on 2.0.0rc11 (BTC) | Filled on 1.231.0 (BTC) |
|---|---:|---:|
| Trade first, book update 1 ms later | 0 | 0 |
| Book update first, trade 1 ms later | 0.05335 | 0 |
| Trade first, book update 69 ms later | 0 | 0 |
| Book update first, trade 69 ms later | 0.05335 | 0 |
| Same arrival time, trade first | 0 | 0 |

69 ms is the median time between successive blocks in the hour's BTC L4 diffs; the replay uses it as a simulated delay. The fill is consistent with the double subtraction described in the issue: after the book update the queue ahead is 0.10670 BTC, and subtracting the 1.02618 BTC trade again would go 0.91948 BTC past it, more than the whole order.

Two controls check the setup. On 2.0.0rc11, a one-lot order behind a level that kept more than the trade (block 1,264,631,875) does not fill in any sequence. On both versions, the same 0.05335 BTC order at that price with the level removed from the starting book, so nothing is displayed ahead of it, fills in full in all five sequences. The zeros above do not come from an engine that ignores trades.

## The hour

From 12:00 to 13:00 UTC there were 8,515 paired BTC executions. 7,795 had a matching reduction of the maker's order, 2,094 of those had no other change at that level in the block, 1,691 of those held more than the trade before the block, and 51 of those left less than the trade size. Each of the 51 was replayed with its own test order: with the book update 69 ms first, all 51 filled in full, 0.33750 BTC in total; with the trade 69 ms first, none filled. Every one of the 51 was chosen because a second subtraction would pass its test order, so 51 of 51 confirms the mechanism; it is not an estimate of how often live backtests hit it. The archive does not show which arrival order a live feed delivered.

Two checks on the rebuilt book:

- At 13:00 UTC, the book rebuilt from the 12:00 L4 snapshot plus every diff matched the size at every one of the 24,517 price levels in the archive's own 13:00 L4 snapshot.
- At the selected price, the rebuilt level matched all 12 of the archive's 20-level L2 snapshots within 3 seconds of the block: 7 showed the level, and 5 left it out inside their displayed depth, read as empty.

## Run it

```bash
git clone https://github.com/0xArchiveIO/0xarchive-quant
cd 0xarchive-quant/examples/nautilus-late-trade-false-fill
python3.14 -m venv .venv && . .venv/bin/activate   # Python 3.13 or 3.14
python -m pip install -r requirements.txt
python -m pytest -q                                 # offline, no key
export OXARCHIVE_API_KEY=0xa_your_api_key           # free: 0xarchive.io/signup
python -m jupyter lab nautilus_late_trade_false_fill.ipynb
```

`requirements.txt` pins `nautilus_trader==2.0.0rc11`; its upstream tag `v2.0.0rc11` points to commit 94490f6e9. The offline tests include a synthetic case in the shape of the issue's example and assert the late-trade fill on 2.0.0rc11; they do not test other versions. The notebook's regression cell prints PASS when the test order gets no fill in all five sequences and FAIL otherwise; the replay code supports 2.0.0rc11 and 1.231.0.

To add the 1.231.0 column, install it in a second environment and point the notebook at that interpreter:

```bash
python3.14 -m venv ../venv-control
../venv-control/bin/pip install nautilus_trader==1.231.0
NAUTILUS_CONTROL_PYTHON=../venv-control/bin/python python -m jupyter lab nautilus_late_trade_false_fill.ipynb
```

The notebook reads December 20, 2026, from a 12:00:00.000 UTC L4 snapshot and the trades and diffs after it up to 13:00:00.000 UTC. Free keys read the most recent 30 days, measured to the second (and not the current day once an account is past its first 30 days), so the published hour is readable on Free until January 19, 2027 at 12:00 UTC; after that, set `DAY` in the first code cell to a recent date before today. Another date runs the same steps on different executions. Build and above read the full retained archive.

## What it costs

The run reads 146 pages across the two L4 snapshots, trades, L4 diffs and L2 history, estimated at 325 credits from an empty cache ([credits](https://docs.0xarchive.io/credits)). The client stores responses in `data/cache/projected-v1`, with account fields removed; with that cache present a rerun makes no requests. Keep the cache out of Git.

## Notes

- Issue #6000 was open with no comments on December 21, 2026 at 16:05 UTC. The notebook tested 2.0.0rc11 and 1.231.0, not the current development branches.
- The replay starts NautilusTrader from the ten best rebuilt levels on each side, then sends one aggregated level update and one trade. It does not replay the full L4 event sequence.
- The 51-case sweep covers one BTC hour on 2.0.0rc11. The 1.231.0 comparison covers the selected execution and the positive control.

## More

- [hyperliquid-queue-replay](../hyperliquid-queue-replay/): follow one order through the queue with L4 data
- [hyperliquid-backtest](../hyperliquid-backtest/): fill a strategy's orders against stored 20-level books
- [L4 order book data](https://0xarchive.io/data-types/l4-order-books), [trade data](https://0xarchive.io/data-types/trades) and [API reference](https://docs.0xarchive.io)

The code is MIT licensed ([LICENSE](../../LICENSE)). Data you pull from the API is covered by the
[0xArchive Data License](https://0xarchive.io/policies/data-license); keep raw pages local.
