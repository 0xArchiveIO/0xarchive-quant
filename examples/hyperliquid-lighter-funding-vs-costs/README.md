# Does funding across Hyperliquid and Lighter cover both trades?

Not for holds up to 30 days. Long on one venue and short on the other in equal size, $10,000 a leg, with the direction taken from the previous 24 settlements, lost on average 10.7 bps of one leg after 1 day, 8.2 bps after 7 days and 2.7 bps after 30 days (BTC, ETH, SOL, HYPE, XRP; January 30 to December 21, 2026; Hyperliquid base-tier taker, Lighter Standard). Net is funding plus the change in the price gap between the venues, minus fees, spread and depth on four fills. Without the price gap the three figures are -11.1, -8.9 and -3.4.

![Mean net result and share of entries ending positive by holding period. Lighter Standard is below zero at 30 days and its 95% intervals span zero at 30, 45 and 60 days; 16% of entries are positive at 7 days and 44% at 30 days](net_by_holding_period.png)

## Result, $10,000 a leg, Lighter Standard

Basis points of one leg's notional, mean per entry.

| Days held | Entries | Funding | Hyperliquid fees | Spread and depth | Price gap change | Net | 95% interval | Ending positive |
|---:|---:|---:|---:|---:|---:|---:|---|---:|
| 1 | 1,428 | 0.79 | -8.99 | -2.88 | 0.36 | -10.72 | -11.0 to -10.5 | 1% |
| 3 | 1,401 | 1.74 | -8.99 | -2.87 | 0.57 | -9.55 | -10.1 to -9.0 | 5% |
| 7 | 1,371 | 3.00 | -8.98 | -2.92 | 0.66 | -8.24 | -9.2 to -7.2 | 16% |
| 30 | 1,252 | 8.50 | -9.01 | -2.91 | 0.75 | -2.68 | -6.7 to 2.5 | 44% |

- **Break-even.** None of the tested holding periods (1, 3, 7, 14, 30, 45 and 60 days) has a mean interval entirely above zero. The estimated mean stays at or above zero from day 42 to day 60, but its intervals span zero at 30 days (-6.7 to 2.5), 45 days (mean 0.6, -5.2 to 6.6) and 60 days (mean 2.4, -7.2 to 10.8). Half of entries collect, at some point within 30 days, enough settled funding to pay the round-trip cost estimated at entry.
- **Missing exits.** The figures above leave out entries whose scheduled exit has no usable book (91 to 105 entries at 7 days and longer, besides 122 with no entry book). That is only known afterwards, so the study also holds each such position until the next usable book, 12 hours or more later. The mean is then -3.4 bps at 30 days, -0.1 at 45 and 2.5 at 60.
- **Same entries.** Longer holds use earlier entries: the last entry is December 20 for 1 day and October 22 for 60 days. On the same 1,208 entry days and coins at every holding period, with late exits where needed, the mean is -10.6 at 1 day, -8.1 at 7, -2.7 at 30, 0.6 at 45 and 2.5 at 60. The mean change per entry is positive from 1 to 7, 7 to 30 and 30 to 60 days. The 45 and 60 day means span zero.
- **Order size.** After 7 days the mean is -7.1 bps at $1k, -8.2 at $10k, -11.8 at $100k and -19.7 at $1M. 13% of otherwise priceable entries could not be filled from visible depth at $100k and 45% at $1M; those are left out of their rows, which changes the mix of coins. On the 760 entries that fill at all four sizes the figures are -6.7, -7.3, -10.0 and -19.7.
- **Lighter account type.** Plus (1 bp taker) lowers the Standard means by about 2 bps and Advanced (2.8 bps) by about 5.6 bps.
- **Execution delay.** Not modeled. Each fill uses the stored order book snapshot at entry or exit. Lighter delays taker orders by 300 ms on Standard and Plus accounts and by 140 ms on Advanced.
- **Price gap.** The change in the price difference between the venues averaged under 1 bp, but 5% of 1-day entries moved more than 4.8 bps against the position and 5% more than 5.6 bps for it.
- **By coin.** XRP held 30 days is the only coin and tabled period with a positive median (9.4 bps). It is one of five coins over about ten non-overlapping months. The five are large markets listed on both venues, picked by hand, so nothing here speaks for other markets.

The [notebook](funding_vs_costs.ipynb) has the full tables, non-overlapping windows, fee sensitivity, other direction rules and what is not modeled. It is a simulation against stored order books, not trading advice.

![Stacked components of the mean result by holding period and order size: fees and book depth outweigh funding in every cell](components.png)

## Run it

```bash
git clone https://github.com/0xArchiveIO/0xarchive-quant
cd 0xarchive-quant/examples/hyperliquid-lighter-funding-vs-costs
python3 -m venv .venv && . .venv/bin/activate   # Python 3.12 or later
python -m pip install -r requirements.txt
python -m pytest -q                              # offline, no key
export OXARCHIVE_API_KEY=0xa_your_api_key        # https://0xarchive.io/signup?utm_source=funding-vs-costs&utm_medium=devtool&utm_campaign=devtools-2026-12
python -m jupyter lab funding_vs_costs.ipynb
```

The window starts where Lighter order-book history starts (January 29, 2026) and is fixed, so it needs a [Build or higher plan](https://0xarchive.io/pricing?utm_source=funding-vs-costs&utm_medium=devtool&utm_campaign=devtools-2026-12). Free keys read only the most recent 30 days, which is too short for this study.

A run from an empty cache makes about 9,000 API requests, about 9,000 credits, and takes about 20 minutes. Responses are cached in `data/`, which is not committed.

## Data

| What | Source |
|---|---|
| Order books | [0xArchive](https://docs.0xarchive.io?utm_source=funding-vs-costs&utm_medium=devtool&utm_campaign=devtools-2026-12) `/v1/lighter/orderbook/{coin}/history` (all levels) and `/v1/hyperliquid/orderbook/{coin}/history` (20 levels a side) |
| Hyperliquid oracle price (sample nearest each settlement) | 0xArchive `/v1/hyperliquid/openinterest/{coin}` |
| Settled Hyperliquid funding | Hyperliquid's public [`fundingHistory`](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/perpetuals) |
| Settled Lighter funding | Lighter's public [`fundings`](https://apidocs.lighter.xyz/reference/fundings) |
| Fees, read December 22, 2026 | [Hyperliquid](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees): tier 0 taker 4.5 bps. [Lighter](https://docs.lighter.xyz/trading/trading-fees): Standard 0, Plus 1.0, Advanced (0 LIT) 2.8 bps |

Both venues settle every hour, and a positive rate means longs pay shorts ([Hyperliquid](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/funding), [Lighter](https://docs.lighter.xyz/trading/funding)).

The 0xArchive funding routes record what each venue shows between settlements. On Hyperliquid that is the running estimate, so the last sample before the hour is close to the settled rate; on Lighter it is the last settled rate. The notebook compares both with the settled history.
