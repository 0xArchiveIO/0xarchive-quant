# Replay the queue ahead of one Hyperliquid order

A 0.99 SOL ask joined the Hyperliquid book at 60.607 on December 9, 2026 and filled 4.69 seconds later, by block timestamps. When its join block closed, 1,290.78 SOL rested ahead of it. From the moment it joined until it filled, 25 orders ahead of it were canceled, 3 Add Liquidity Only (ALO) orders were inserted ahead of it, and 6 orders ahead of it filled. This script rebuilds that queue order by order from 0xArchive L4 snapshots and diffs, checks the rebuilt book against the API's full book, and compares the result with what total depth at the price can tell you.

![SOL ahead of a 0.99 SOL ask at 60.607 on December 9, 2026. The black line is the L4 replay at block closes. The shaded range lies between two estimates from total depth alone, one assuming every cancel was ahead of the order and one assuming every cancel was behind it.](output/queue_ahead.png)

Total depth sums every resting order at the price, including the ones behind yours. 402 ms after the order joined, 1,048.71 SOL left the level in one block. The L4 replay shows 869.98 SOL of it was ahead of the order and 178.73 SOL behind, so the size ahead fell from 1,304.10 to 434.12 SOL. An observer who knew the size ahead at the join but then saw only total depth would get two different answers: 189.04 SOL if every cancel had been ahead of the order, 596.48 SOL if every cancel had been behind it. Total depth also does not show where new size lands in the queue: the three ALO orders inserted ahead of this one added 73.18 SOL.

## Run it

```bash
git clone https://github.com/0xArchiveIO/0xarchive-quant
cd 0xarchive-quant/examples/hyperliquid-queue-replay
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=...   # free key: https://0xarchive.io/signup?utm_source=github&utm_medium=readme&utm_campaign=quant-queue-replay
python queue_replay.py
```

The default run replays SOL from 12:00 to 12:10 UTC on December 9, 2026. It writes the chart, `queue_trace.csv`, `level_depth.csv` and `summary.json` to `output/`, and the target level's events to `fixtures/target_level.json`. With the same arguments, a rerun reads `data/cache` and makes no API requests.

`--symbol`, `--start` (RFC 3339 with offset), `--minutes` and `--side` (`B` or `A`) choose another window and side. The target is chosen by the rule below, so another window may have no candidate.

## Data access and cost

Every plan, Free included, can read the L4 book, L4 diffs and trades used here. Free serves the most recent 30 days, so a Free key can fetch the default window until it is more than 30 days old; after that, use a recent `--start`. Build and above read the full retained archive ([plans](https://0xarchive.io/pricing?utm_source=github&utm_medium=readme&utm_campaign=quant-queue-replay)).

From an empty cache, the default window took 25 API requests, an estimated 58 credits. Free includes 50,000 credits a month. The tests and the committed fixture need no key and no network.

## How the replay works

1. Read the full L4 book at the window start. Within each price level, the API lists resting orders in queue order.
2. Apply every L4 diff in `(block_number, seq)` order. `new` adds an order at the back of its level, or directly ahead of the order named in `insert_before`; if that order has already left the level, the new one goes to the back. A `new` for an order already on the book moves it. `update` changes the size, and an update to 0 removes the order. A later `remove` for an order already removed that way is ignored; this window had 328.
3. Compare the rebuilt book with the API's book at block closes, the points its snapshots describe.
4. Match maker trades to size decreases by order ID, side, price and millisecond. An order ahead that left with a matching maker fill counts as filled; one that left without a fill counts as canceled.

The replay was compared with API snapshots at the join and fill block closes and at 12:02, 12:04, 12:06, 12:08 and 12:10 UTC. Every order ID, size and within-level order matched across the full book, in all 63,924 level comparisons.

## Error checks

The script exits with an error instead of writing results when:

- a `(block_number, seq)` key repeats or goes backwards, within a page or across pages;
- an `update`, `remove` or `insert_before` names an order the replay has never seen, the sign of a missing event;
- a snapshot disagrees with the rebuilt book on any order or size, or on queue order at the target's level.

`python -m unittest -v` runs 16 offline tests. The committed fixture, 239 events at the target's level, replays to the API's 8 orders at that level at the fill block close. Tests check that a missing `new` or `remove` stops the replay or fails that end-state check, that two events out of order stop it, and that removing any single event from the fixture fails its event count and digest check.

## Choosing the order

In the first five minutes, 4,291 new orders were still at their side's best price when their join block closed. 82 of them filled completely as makers at that price in a later block, with no reprice or unexplained size change, and their level matched the API at every check. 19 of those had at least one cancel, one ALO insert and one fill ahead of them. The script picks the one with the most changes ahead (34), breaking ties by join block, then `seq`, then order ID. The rule is in `study.py`.

## Limits

- Queue order comes from the order Hyperliquid's snapshots list within each level and the `insert_before` references in its diffs. The script assumes no other matching rules.
- `insert_before` exists on data from July 21, 2026. Before that date, ALO inserts cannot be placed in the queue from diffs.
- Hyperliquid can change an order's queue position on some modifications that change only its size, and the diffs do not always show the new position. That is why queue order is checked against snapshots. In this window, no level disagreed.
- Between snapshots, queue position comes from the diffs, not from an observed book.
- All 559 maker trades in the window matched an order ID, price and millisecond. For 553, side and size reconciled with exactly one size decrease. The other 6 were partial fills that could match more than one, so they stay unlabeled. All 9 maker trades at the target's price and side while it rested reconciled.
- This traces one selected order in one ten-minute window. It gives no fill probability.

## Files

- `queue_replay.py`: fetches, replays, verifies and writes the outputs
- `replay.py`: book and diff rules
- `study.py`: target selection, trace and fixture
- `chart.py`: the chart and the depth-only range
- `oxa.py`: API key, paging, retries on rate limits, credit estimate and cache
- `output/queue_trace.csv`: 72 events at the target's level from its join to its fill, with orders and size ahead after each
- `output/level_depth.csv`: one row per block close with activity at the level, from join to fill: total depth, L4 size ahead and the two depth-only estimates
- `output/summary.json`: window, target, event counts, selection counts, snapshot checks, trade matches and API usage
