# funding_flip.py: fails nulls

**Verdict: fails nulls** (rung 2 of 6: loses after costs / fails nulls / in-sample only / holds out of sample / passes deflated Sharpe / passes sealed holdout).
- nulls: flipped Sharpe -1.40, random at or above 0%, stale at or above 20% (bar 5%)

2025-05-01 to 2026-09-01, params {"lookback": "3d"}.

| Check | Result |
|---|---|
| After costs | Sharpe 1.06, return +60.36%, max drawdown 39.16%, fees 822.78, funding paid -420.70 |
| Against BTC | alpha +43.54% a year, beta -0.03, information ratio 0.95 |
| Nulls | flipped Sharpe -1.40; random mean -0.61, +0.00% at or above; stale mean 0.41, +20.00% at or above; redrawn every 24 h |
| Clock phases | 6 clocks, 4 h apart: returns +22.26% to +88.93%, 0 of 6 lose |
| Split at 2026-03-22 | picked {"lookback": "1d"}: Sharpe 1.22 before, 0.70 after |
| Walk-forward | 6 folds, Sharpe 0.97, return +32.78% |
| Deflated Sharpe | 0.89 over 2 trial(s) (the study ledger); luck's best: Sharpe 0.00 |
| Robustness | +100.00% of 2 grid points positive; weakest neighbour 0.99x the best; top market BTC made +100.00% of gains |
| Holdout | sealed from 2026-09-01 |

Notes:

- one market: without BTC the strategy made nothing

Result hash `37352391c6eff64e`, receipt `85b7acbfd45064e753ff1e9aaae9d177170652cf38a6d5568e34f563f23bea11`.
