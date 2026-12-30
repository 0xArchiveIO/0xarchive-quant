# Estimate your place in a Hyperliquid order queue

`benchmark.py` compares nine ways to track how much size is ahead of a resting order with the actual size ahead, rebuilt order by order from Hyperliquid L4 data. Each one starts from the true size ahead, then sees the total size at the order's price once per block and the size that traded there. Across 18 ten-minute BTC, ETH and SOL windows, the lowest average error was 11.3% of the other orders' size at that price.

![Average queue-position error with book totals once per block, over 18 windows. Size match, else power 2: 11.3%. Power 2: 11.9%. Power 3: 12.0%. Power 2 with a 400 ms correction: 12.3%. Proportional: 12.8%. Size match only: 13.5%. Log: 14.2%. Every cancel behind you: 15.0%. Every cancel ahead of you: 16.6%.](output/error_by_estimator.png)

- **Size matching with a fallback had the lowest average error.** The rule checks whether a cancel has the same size as a recent add. A match suggests the canceled order joined behind you. [Firoozye and Treleaven (2026)](https://arxiv.org/abs/2612.36065) found that size matching accounts for most of the accuracy gain over fixed rules on 71 US stocks and E-mini S&P 500 futures. Used only for cancels that match, with power 2 for the rest, it had a lower average error than power 2 in all 18 windows.
- **Size matching alone lost to power 2 on block totals.** With every order change visible, it had a lower average error than power 2 in 14 of 18 windows. With totals once per block, adds and cancels net out, and it did not beat power 2 in any window. Section 7 of the paper reports that size matching fails when stock updates are reduced to a net change that also includes trades. Here, the estimators see traded size separately.
- **New orders can land ahead of you.** In the paper's estimator (section 4.1), an add never changes the size ahead. Post-only (ALO) orders on Hyperliquid can [pay a priority fee](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/priority-fees) to go ahead of orders placed in the last 400 ms at the same price. For orders tracked in the second half of each window, 26.9% of the 5,226,900 adds in later blocks less than 400 ms after joining landed ahead. At 400 ms or later, none of 4,151,826 did. An add is a new order, an order moved to that price or a size increase. It counts once for each order tracked there, including in a block where that order then leaves. Every add that landed ahead carried an `insert_before` reference in the diffs. These counts show where size landed, not whether a fee was paid.

Book totals do not say whether a cancel or an add was ahead of you. The chart below gives power 2 each of those facts from L4 data. It uses a feed that shows every order change, so compare its bars with each other, not with the first chart.

![Average queue-position error with every order change visible, over 18 windows. Power 2: 13.0%. Size match, else power 2: 10.9%. Power 2 told where adds landed: 9.7%. Told where cancels were: 7.2%. Told both: 0.0%.](output/error_sources.png)

## Run it

Use Python 3.11 or later.

```bash
git clone https://github.com/0xArchiveIO/0xarchive-quant
cd 0xarchive-quant/examples/hyperliquid-queue-estimators
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=...   # free key: https://0xarchive.io/signup?utm_source=github&utm_medium=readme&utm_campaign=quant-queue-estimators
python benchmark.py
```

The default run uses ten minutes of SOL from 12:00 UTC on December 22, 2026. It fits on the first five minutes and scores orders that join in the last five. With an empty cache, it used 23 API pages and an estimated 50 credits. It writes `summary.json` and both charts to `data/run`. Choose another window with `--symbol`, `--start` (a timestamp with a UTC offset) and `--minutes` (even, 4 to 20).

`python benchmark.py --published` reruns the 18 fixed windows into `output`: 560 API pages, an estimated 1,676 credits the first time. Raw responses are cached in `data/cache`, which Git ignores, and reused.

Free includes 50,000 credits a month and reads the most recent 30 days, measured to the second at each request. After an account's first 30 days, Free keys cannot read the current UTC day. When the default window is out of reach, pass a recent `--start`. The first `--published` windows pass out of reach of Free keys at 03:00 UTC on January 9, 2027, so start an uncached run well before then. Build and above read the full retained archive ([plans](https://0xarchive.io/pricing?utm_source=github&utm_medium=readme&utm_campaign=quant-queue-estimators)).

## The estimators

Every estimator takes trades off the front of the queue. They differ in how much of a cancel they count as ahead of you. One also counts part of an early add.

| Estimator | Share counted as ahead | Mean | Median | 90th percentile |
| --- | --- | ---: | ---: | ---: |
| Size match, else power 2 | a fitted share if the size matches a recent add, else power 2 | 11.3% | 5.0% | 32.2% |
| Power 2 | ahead² / (ahead² + behind²) | 11.9% | 5.5% | 33.6% |
| Power 3 | the same with cubes | 12.0% | 5.6% | 33.9% |
| Power 2, 400 ms correction | power 2, plus a fitted share of adds in the first 400 ms counted as ahead | 12.3% | 7.2% | 32.0% |
| Proportional | ahead / (ahead + behind) | 12.8% | 5.8% | 36.2% |
| Size match only | one fitted share for matching sizes, another for the rest | 13.5% | 5.6% | 38.7% |
| Log | log(1 + ahead) / (log(1 + ahead) + log(1 + behind)) | 14.2% | 6.3% | 40.3% |
| Every cancel behind you | 0 | 15.0% | 6.1% | 43.8% |
| Every cancel ahead of you | 1 | 16.6% | 7.4% | 48.0% |

Ahead and behind are in units of the traded asset. Each tracked order keeps up to 32 unmatched add sizes, its recent adds. A cancel removes the oldest matching size. An add to a full buffer replaces the oldest entry. With totals once per block, those are net adds. After every change, the estimate is kept between zero and the size of the other orders at the price. This table uses book totals once per block. Each figure is computed per window, then averaged with equal weight for each window. `output/summary.json` has every window, the 99th percentile and the same figures with every order change visible.

With book totals once per block, the 400 ms correction reduced average error relative to power 2 in 2 of 18 windows and reduced 90th-percentile error in all 18.

## How the score works

1. **Rebuild the book.** The script applies every L4 diff after the start time, through the end time, to a full snapshot and compares the result with the API's full book every two minutes. Order IDs, sizes and queue order matched at all 90 checkpoints. Any mismatch stops the run.
2. **Pick orders.** It takes every order that first appeared in a block and rests at one of the five best prices on its side when the block closes. It follows the order until the block of its first fill, change or cancel, or the end of the window.
3. **Fit, then score.** The script fits shares on L4 data from the first half of each window and scores orders that join in the second half, five minutes each here. It fits separate shares for cancels that match a recent add, cancels that do not, and adds less than 400 ms after joining. With every order change visible, each share is the size added or canceled ahead of the tracked orders divided by all the size added or canceled in that group. With totals once per block, first subtract traded size from the previous actual size ahead, stopping at zero. For net adds, sum the increases from that baseline and divide by total net added size. For net cancels, sum the decreases from that baseline and divide by total net canceled size. Single blocks can count as negative. Each share is held between 0 and 1. 302,444 orders had at least one observation, 3,627,381 observations in total. Every observation counts equally within its window, so an order that sees more activity counts more.
4. **Measure.** At each later block with order activity at the order's price and side, the error is the absolute difference between estimated and actual size ahead, divided by the total size of the other orders there. The block where the order first fills, changes or cancels is not scored, and neither is a block that leaves no other size at the price.

With totals once per block, the script takes the change in total size, adds back the size that traded, and treats what is left as one add or one cancel. Trades are applied first. The script processed 3,634,985 pairs of a tracked order and a later block with activity at its price. Of these, 7,604 left no other size at the price and were not scored. In 21, more size traded than the other orders held at the start of the block, so the estimate drops to zero before the rest of the change is applied. Traded size comes from maker fills matched to L4 order changes.

## Limits

- Every estimator starts from the actual size ahead at the close of the block the order joined in. The scores measure tracking error, not the error in a starting guess.
- The sample is six start times from December 10 to 21, 2026, on three liquid markets. Each window fits its own shares, so the results do not show how a fit holds up on later days.
- "Size match only" is the paper's two-constant rule, with both constants fitted to each window. "Size match, else power 2" replaces the constant for unmatched cancels with power 2. The paper's trained models are not tested, and its error figures come from other markets and a different sampling, so they are not comparable with these.
- Maker fills are matched to decreases in order size by order ID, side, price and millisecond. Any decrease left over counts as a cancel. The script stops if fewer than 95% of the maker fill rows returned match. At least 98.1% matched in every window. That is a share of rows, not of traded size.
- The script accepts windows starting at or after 17:00 UTC on July 21, 2026, the first full minute of recorded queue placement in the diffs.
- The script handles markets with order sizes of up to five decimals and stops on finer sizes in snapshots, order changes or trades.

## Fill-probability companion (`fill_prob.py`)

`benchmark.py` measures how accurately each rule tracks size ahead. `fill_prob.py` asks whether adding those block-level queue estimates improves the probability assigned to a **first matched maker fill** (including partial fills) within 1, 5 or 10 seconds, before the order's first modification or withdrawal.

```bash
python fill_prob.py                  # single 10-minute SOL window (reuses cache; ~50 credits uncached)
python fill_prob.py --published      # all 18 windows (~5-hour replay from cache; writes output/fill_prob_block.json)
```

In each 10-minute window, orders that join in the first five minutes are used to fit a shared five-feature logistic model `P(Fill by H | x_t, true_ahead)` (using competing depth, own size, order age, log distance to the same-side touch in bps, and true queue fraction) on uncensored observations, alongside a `no_queue` logistic control using only the observable features and a `train_prevalence` constant baseline. On the held-out second five minutes, each deployable L2 rule's queue estimate is substituted into that fixed predictor at touched block closes with positive competing volume, starting from true starting position at join. Each covered `(t, H)` is partitioned into a first fill within `H`, an uncensored non-fill still open at `t + H`, or a censored withdrawal/modification before `H`. Inverse probability of label observation weighting (`IPOW`, capped at 20 and normalised) is reported as a sensitivity check for state-dependent censoring. Lower Brier score is better.

| Horizon | Censored | `no_queue` Brier | `power_2` Brier | `size_match_power_2` | `power_2_jump` | `cancels_behind` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 s  | 36.43% | 0.009765 | 0.009650 (13/18) | 0.009656 (13/18) | **0.009604** (15/18) | 0.009646 (14/18) |
| 5 s  | 65.67% | 0.047582 | 0.045184 (16/18) | 0.045128 (16/18) | 0.045103 (18/18) | **0.044667** (17/18) |
| 10 s | 76.76% | 0.076207 | 0.072020 (18/18) | 0.071880 (18/18) | 0.072585 (18/18) | **0.070886** (18/18) |

Parentheses show windows (out of 18) beating `no_queue` on Brier score. All Brier scores cover only **uncensored observations** (for example, at 10 s with 76.76% censored on average, only the remaining ~23% of observations are scored). Each of these four rules beats `no_queue` in 13--18/18 windows depending on horizon, though the best queue-position tracker (`size_match_power_2`) is not always the best first-fill forecaster: `power_2_jump` leads at 1 s and `cancels_behind` leads on average at 5 s and 10 s (and `size_match_power_2` beats `power_2` in 12/18 windows at 5 s and 10 s). The top rule at each horizon is preserved under `IPOW`, though several intermediate rankings shift.

## Files

- `benchmark.py`: picks orders, fits, scores and writes the summary
- `fill_prob.py`: censoring-aware first-fill probability companion benchmark
- `estimators.py`: the estimators
- `window.py`: loads a window and checks the rebuilt book against full snapshots
- `replay.py`: book rules and the match between fills and order changes
- `oxa.py`: API key, paging, retries and cache
- `chart.py`: both charts
- `test_estimators.py`, `test_fill_prob.py`: offline tests, run with `python -m unittest -v`

To follow one order through the queue event by event, see [hyperliquid-queue-replay](../hyperliquid-queue-replay/).
