# Would your limit order have filled? Four backtest rules on real Hyperliquid orders

A backtest has to guess whether a resting limit order would have filled. `fill_rules.py` asks four common rules about orders that really rested on Hyperliquid, where L4 order-level data shows what happened to each one. Across 18 ten-minute BTC, ETH and SOL windows it scored 743,906 orders, of which 11,110 filled. Counting a fill whenever a trade reached the order's price claimed 96,674 fills, 8.7 times as many as really happened.

<img src="output/fills_by_rule.svg" width="480" alt="Fills claimed by each rule, 18 ten-minute windows, December 10 to 21, 2026. Real fills: 11,110. Touch: 96,674, 11.5% right. Trade-through: 2,996, 100% right. Trades-only queue: 12,197, 79.3% right. Power-2 queue: 12,789, 77.9% right.">

| Rule | Fills claimed | Real | Found |
| --- | ---: | ---: | ---: |
| Touch | 96,674 | 11.5% | 100% |
| Trade-through | 2,996 | 100% | 27.0% |
| Trades-only queue | 12,197 | 79.3% | 87.0% |
| Power-2 queue | 12,789 | 77.9% | 89.7% |

"Real" is the share of claims where the order did fill. "Found" is the share of the 11,110 real fills that the rule had claimed by the end of the block in which they happened.

- **Both queue rules had a head start.** They were given the true size ahead of each order. Most backtests have to estimate it, which adds error that the 79% and 78% do not include.
- **Early claims count as real.** If the order filled later, the claim still counts. That is 3,438 of touch's 11,110 correct claims (31%), 320 of the trades-only rule's 9,668 and 517 of power 2's 9,966.

What makes each rule claim a fill:

- **Touch:** an order on your side trades at your price or a worse one. "Your side" is the resting side of the trade: bids for a bid, asks for an ask. A worse price is a lower bid or a higher ask.
- **Trade-through:** an order on your side trades at a worse price than yours. This counts as a fill under every rule.
- **Trades-only queue:** the size traded at your price exceeds the estimated size ahead of you.
- **Power-2 queue:** the same, but part of each block's net drop in size from other causes also counts as ahead.

## What goes wrong

- **Touch is worst at the best price.** It claimed 11.3 times as many fills there as really happened, and 1.2 times as many at prices 2 to 5. In single windows, the total ranged from 3.3 to 18.4 times.
- **Trade-through is late.** It made no false claims here, because orders at your price fill before orders at a worse one. Of the 9,752 real fills with a full minute left in the window, a trade at a worse price came in the same block for 26%, within 1 second for 35%, within 10 seconds for 65% and within 60 seconds for 87%.
- **Nearly all false queue claims followed a new order landing ahead.** That had happened in all 2,529 of the trades-only rule's false claims and in 2,682 of power 2's 2,823. The trades-only rule starts from the true size ahead, and no resting order in these windows grew in place, so only a later order landing in front could make its estimate too low. Post-only orders on Hyperliquid can [pay a priority fee](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/priority-fees) to go ahead of orders placed in the last 400 ms at the same price. Book totals do not show where a new order landed.

## What each rule does to results

This chart compares each order's price with the midpoint ten seconds after its fill, or after the rule's first claim. Real fills averaged 0.25 basis points against the order. Touch claims averaged 0.70 in its favor, and touch looked better than the real fills in all 18 windows. Trade-through looked worse in 16 of 18.

**Both queue rules still look too good.** Their claims averaged a loss of 0.07 and 0.05 basis points, less than a third of the real 0.25, and they looked better than the real fills in 16 of 18 windows.

<img src="output/markout_10s.svg" width="480" alt="Average distance from the order price to the midpoint 10 seconds after the fill or the rule's first claim, positive in the order's favor. Real fills: -0.25 basis points. Touch: +0.70. Trade-through: -1.31. Trades-only queue: -0.07. Power-2 queue: -0.05.">

## Run it

Use Python 3.11 or later.

```bash
git clone https://github.com/0xArchiveIO/0xarchive-quant
cd 0xarchive-quant/examples/hyperliquid-fill-rules
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=...   # free key: https://0xarchive.io/signup?utm_source=github&utm_medium=readme&utm_campaign=quant-fill-rules
python fill_rules.py
```

The default run scores ten minutes of SOL from 12:00 UTC on December 22, 2026. It uses 23 API pages, an estimated 50 credits, and writes `summary.json` and both charts to `data/run`. Choose another window with `--symbol`, `--start` (a timestamp with a UTC offset) and `--minutes` (even, 4 to 20).

`python fill_rules.py --published` reruns the 18 fixed windows into `output`: 560 API pages, an estimated 1,676 credits. The script deletes each window's downloaded pages after scoring it. Add `--keep-cache` to keep them, so an identical run costs nothing.

Free keys can read the first published window until January 8, 2027, 7 PM PT (03:00 UTC on January 9); after that, pass a recent `--start` from a completed UTC day or use [Build or higher](https://0xarchive.io/pricing?utm_source=github&utm_medium=readme&utm_campaign=quant-fill-rules).

## How the score works

1. **Rebuild the book.** The script applies every L4 order change to a full snapshot and compares the result with the API's full book every two minutes. Order IDs, sizes and queue order matched at all 90 checkpoints. Any mismatch stops the run.
2. **Pick orders.** It takes every order that first appeared in a block and rests at one of the five best prices on its side when the block closes. It follows the order until its first fill, change or cancel.
3. **Ask each rule, block by block.** The queue rules start from the true size ahead of the order. Trades at the price reduce it, and a rule claims a fill once more has traded than its estimate. Power 2 takes any net drop in size during the block that was not traded and counts ahead² / (ahead² + behind²) of it as ahead. After each block, both estimates are capped at the size of the other orders still at that price.
4. **Compare with what happened.** A real fill is a maker trade matched to the order by ID, side, price, time and size. The first fill counts, even a partial one: 4,313 of the 11,110 were smaller than the order. The score asks whether an order filled, not how much of it.

Most orders do not rest for long: 67% of those scored filled or left within a second. Both queue rules were less accurate on orders that rested longer than that. For power 2, 89% of claims were real under a second, 71% from 1 to 10 seconds and 74% after that. `output/summary.json` has these figures by resting time, by price and for each window.

## Limits

- These are past orders placed by other traders. An order of yours would change the queue, and other traders might react to it. The ten-second results leave out fees and are not a profit estimate. They cover the 10,828 real fills with ten seconds left in the window.
- The sample is six start times from December 10 to 21, 2026, on three liquid markets.
- Some orders were canceled in a block that also had trades at their price or a worse one. No rule here counts those trades. Hyperliquid [processes cancels before orders that take liquidity](https://hyperliquid.gitbook.io/hyperliquid-docs/hypercore/order-book) within each batch of a block, but a block can have more than one batch. Counting the trades that the data lists before the cancel would add 2,074 claims to touch.
- 3,390 orders still resting at the end of a window are not scored, because the data loaded does not show whether they filled later. Touch had claimed 470 of them, the trades-only rule 16 and power 2 18. If they were scored, touch's 11.5% would fall between 11.4% and 11.9%, and the queue rules would move by about 0.1 points at most.
- 95 orders with a maker trade that did not match an order change are not scored either.
- The data does not say whether an order was removed by its trader or by Hyperliquid.

## Files

- `fill_rules.py`: picks orders, runs the rules, scores them and draws both charts
- `window.py`: loads a window and checks the rebuilt book against full snapshots
- `replay.py`: book rules and the match between fills and order changes
- `oxa.py`: API key, paging, retries and cache
- `test_fill_rules.py`: offline tests, run with `python -m unittest -v`

To compare more ways of tracking the queue, see [hyperliquid-queue-estimators](../hyperliquid-queue-estimators/). To follow one order event by event, see [hyperliquid-queue-replay](../hyperliquid-queue-replay/).
