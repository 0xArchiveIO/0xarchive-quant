# Measure survivorship bias in a Hyperliquid backtest

Excluding 20 core perps that Hyperliquid later delisted raised an equal-weight basket’s gross return by **0.52 percentage points**. From January 1 through December 19, 2026 (UTC), the point-in-time basket lost 48.20%. The same strategy restricted to December 21 survivors lost 47.68%. Its maximum drawdown was 0.21 percentage points shallower.

| Universe | Return | Max drawdown |
| --- | ---: | ---: |
| Point-in-time | -48.20% | -61.88% |
| Survivors | -47.68% | -61.66% |

<img src="comparison.png" width="560" alt="Top: the cumulative return gap, survivors minus point-in-time, ends at +0.52 percentage points. Bottom: the survivor filter drops 20 markets at the start and none at the end.">

The survivor basket led by 1.17 percentage points on March 17 and trailed by 0.57 on May 7. The filter changes the weight of every remaining contract. It doesn’t always improve the result. Differences use unrounded returns and drawdowns.

## Which contracts disappeared?

The dates below are the last UTC trading days. Each link goes to a Hyperliquid announcement. Some posts give only the scheduled vote time. Hyperliquid’s [`meta` response](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/perpetuals) confirmed `isDelisted: true` for every contract below on December 21.

| Last trade | Core perps |
| --- | --- |
| [Jan 6](https://t.me/hyperliquid_announcements/496) | FXS |
| [Feb 23](https://t.me/hyperliquid_announcements/521) | OM |
| [May 5](https://t.me/hyperliquid_announcements/540) | MAV, MAVIA, MEW, PROMPT, SCR, USTC, YZY, ZEREBRO |
| [May 25](https://t.me/hyperliquid_announcements/553) | BLAST, CHILLGUY, FTT, TST |
| [Jun 15](https://t.me/hyperliquid_announcements/560) | TON |
| [Jun 25](https://t.me/hyperliquid_announcements/562) | ARK, DOOD |
| [Jun 29](https://t.me/hyperliquid_announcements/567) | IP |
| [Aug 26](https://t.me/hyperliquid_announcements/585) | VINE |
| [Dec 17](https://t.me/hyperliquid_announcements/612) | PNUT |

For example, the May 5 vote notice included TST. TST kept trading until May 25. The script matches Hyperliquid’s `recentTrades` at the final millisecond against 0xArchive trade IDs, prices and sizes for all 20 contracts. It also checks the final daily close and reads the separate `Settlement` price from the archived fills.

## How the baskets work

- **Point-in-time:** Start with the 187 contracts that traded on December 31, 2025. Each UTC day, go long in equal weights at the first traded prices. A listing joins the day after its first daily bar. A contract that settled before the open stays out.
- **Survivors:** Apply the same rule but first discard contracts marked delisted in the [December 21 snapshot](universe.json). That leaves 167 on January 1. Both baskets add 11 listings during the test and finish with 178 contracts. Rebrands count as separate contracts: TON exits and GRAM enters on its own history.
- **Returns:** Mark each holding at the next daily open. At delisting, use the [automatic settlement](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/delisting) and hold the proceeds in cash until the next rebalance. Mark the last day at its close. Compound the daily average returns and measure drawdown from the highest equity so far, including starting capital.

These are price returns before funding, fees and slippage. Daily opens are reference prices, not simultaneous fills. The test measures the effect of choosing the market list with hindsight, not executable profit.

## Run it

From this directory with Python 3.11 or newer, redraw the chart from [daily basket results](baskets.csv) without a key:

```bash
pip install -r requirements.txt
python backtest.py --chart-only
```

To rerun the backtest, set `OXARCHIVE_API_KEY` in your environment. The fixed dates need [full history on Build or above](https://docs.0xarchive.io/rate-limits).

```bash
python backtest.py
```

The [recorded run](summary.json) used 257 archive requests, about [262 credits](https://docs.0xarchive.io/credits). The script caches requests in `data/cache/` and writes fresh results to `data/`. The CSV gives each holding day’s two market counts, cumulative returns in percent and the gap in percentage points.

[0xArchive crypto trading data](https://docs.0xarchive.io): daily candles and trades under `/v1/hyperliquid/`. The script checks `/v1/capabilities` and each symbol’s trade start in `/v1/symbols`. It queries all 235 contracts in the frozen Hyperliquid catalog, including inactive names. Of those, 198 traded during the test. A missing day between a market’s first and last bars stops the run.

[More examples](../../README.md) · [MIT code license](../../LICENSE) · [0xArchive Data License](https://0xarchive.io/policies/data-license)
