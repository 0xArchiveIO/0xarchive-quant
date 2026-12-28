# Does a funding flip predict a reversal on BTC?

**Claim.** When BTC funding falls below its own 30-day average, price rises over the next days, and the reverse.

- **Universe:** BTC perpetual on Hyperliquid
- **Clock:** once a day
- **Signal:** 30-day mean funding minus the recent mean, over 1 day or 3 days
- **Sizing:** fully long or fully short
- **Costs:** engine defaults
- **Window:** May 1, 2025 to September 1, 2026. Data from September 1, 2026 on stays sealed.
- **Killed if:** Sharpe at or below 0 after costs, or the flipped signal does as well

## Result

**Fails nulls.** Two trials.

The better version returned 60% after costs with a Sharpe of 1.06. It passed the rule written above: the flipped signal had a Sharpe of -1.40.

The engine's own checks still rejected it. One of them reruns the strategy ten times on signal values from random earlier dates. Two of those runs matched or beat the better version's Sharpe, 20% against a limit of 5%. So the result doesn't show that the timing of the funding change matters.

The holdout was left sealed because the candidate failed this check. The full report is in [card.md](card.md).

## Rerun it

```bash
export OXARCHIVE_API_KEY="your key"
0xbt data pull --markets BTC --from 2025-03 --to 2026-11
0xbt study init --holdout 2026-09-01
0xbt gauntlet funding_flip.py --start 2025-05-01 --end 2026-09-01 -g lookback=1d,3d --card card.md
0xbt backtest funding_flip.py --start 2025-05-01 --end 2026-09-01 -p lookback=3d
```

The last command should print result hash `37352391c6eff64e` on engine 0.3.2. The data pull is about 3,600 requests and needs a paid plan.
