# Does funding across Hyperliquid and Lighter cover both trades?

For the typical entry, no. Long on one venue and short on the other in equal size, $10,000 a leg, with the direction taken from the previous 24 settlements, lost on average 10.7 bps of one leg after 1 day, 8.2 bps after 7 days and 2.7 bps after 30 days (BTC, ETH, SOL, HYPE, XRP; January 30 to December 21, 2026; Hyperliquid base-tier taker, Lighter Standard).

![Mean net result and share of entries ending positive by holding period. Lighter Standard stays below zero until about six weeks; 16% of entries are positive at 7 days and 44% at 30 days](net_by_holding_period.png)

## Result, $10,000 a leg, Lighter Standard

Basis points of one leg's notional, mean per entry.

| Days held | Entries | Funding | Hyperliquid fees | Spread and depth | Price gap change | Net | 95% interval | Ending positive |
|---:|---:|---:|---:|---:|---:|---:|---|---:|
| 1 | 1,428 | 0.79 | -8.99 | -2.88 | 0.36 | -10.72 | -11.0 to -10.5 | 1% |
| 3 | 1,401 | 1.74 | -8.99 | -2.87 | 0.57 | -9.55 | -10.1 to -9.0 | 5% |
| 7 | 1,371 | 3.00 | -8.98 | -2.92 | 0.66 | -8.24 | -8.8 to -7.1 | 16% |
| 30 | 1,252 | 8.50 | -9.01 | -2.91 | 0.75 | -2.68 | -5.9 to 3.4 | 44% |

- **Break-even.** The mean turns positive at about six weeks (day 42 on all entries, day 38 on the entries that can be held 60 days), and is 2.4 bps at 60 days. Only half of entries collect enough settled funding within 30 days to pay the costs known at entry.
- **Order size.** After 7 days the mean is -7.1 bps at $1k, -8.2 at $10k, -11.8 at $100k and -19.7 at $1M. 13% of entries could not be filled from visible depth at $100k and 45% at $1M; those are left out of their rows.
- **Lighter account type.** Plus (1 bp taker) lowers every Standard figure by 2 bps and Advanced (2.8 bps) by 5.6 bps.
- **Price gap.** The change in the price difference between the venues averaged under 1 bp, but 5% of 1-day entries moved more than 4.8 bps against the position and 5% more than 5.6 bps for it.
- **By coin.** XRP held 30 days is the only coin and tabled period with a positive median (9.4 bps). It is one of five coins over about ten non-overlapping months.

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

The window starts where Lighter order-book history starts (January 29, 2026) and is fixed, so it needs a [Build or higher plan](https://0xarchive.io/pricing?utm_source=funding-vs-costs&utm_medium=devtool&utm_campaign=devtools-2026-12). Free keys read the most recent 30 days; to run on those, move `START` and `END` in `study.py`, and keep in mind that a few weeks cannot test a 30-day hold.

A run from an empty cache makes about 9,000 API requests, about 9,000 credits, and takes a few minutes. Responses are cached in `data/`, which is not committed.

## Data

| What | Source |
|---|---|
| Order books | [0xArchive](https://docs.0xarchive.io?utm_source=funding-vs-costs&utm_medium=devtool&utm_campaign=devtools-2026-12) `/v1/lighter/orderbook/{coin}/history` (all levels) and `/v1/hyperliquid/orderbook/{coin}/history` (20 levels a side) |
| Hyperliquid oracle price at each settlement | 0xArchive `/v1/hyperliquid/openinterest/{coin}` |
| Settled Hyperliquid funding | Hyperliquid's public [`fundingHistory`](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/perpetuals) |
| Settled Lighter funding | Lighter's public [`fundings`](https://apidocs.lighter.xyz/reference/fundings) |
| Fees, read December 22, 2026 | [Hyperliquid](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees): tier 0 taker 4.5 bps. [Lighter](https://docs.lighter.xyz/trading/trading-fees): Standard 0, Plus 1.0, Advanced (0 LIT) 2.8 bps |

Both venues settle every hour, and a positive rate means longs pay shorts ([Hyperliquid](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/funding), [Lighter](https://docs.lighter.xyz/trading/funding)).

The 0xArchive funding routes record what each venue shows between settlements. On Hyperliquid that is the running estimate, so the last sample before the hour is close to the settled rate; on Lighter it is the last settled rate. The notebook compares both with the settled history.
