# 0xArchive Backtest

An agent skill that turns a trading idea into a backtest you can check and rerun. Published by 0xArchive, which also runs the data API it reads.

## What it adds

- **A local engine.** `0xbt`, a deterministic Rust backtester with a Python strategy API. The same engine version, strategy source, data and parameters give the same result hash.
- **A trial ledger.** The engine records each run in a study. The deflated Sharpe counts every distinct result you asked for, not the runs the checks make themselves.
- **A sealed holdout.** By default the engine reserves the last three months. With your approval, it tests one candidate on them, once per study.
- **Fixed verdicts.** Rules in the engine assign the verdict from costs, null tests, unseen data and the number of tries. A check that can't run on a strategy is skipped with a note.

## Requirements

- Python 3.12 or later. Prebuilt engine packages cover macOS, Linux and Windows on x86-64, and macOS and Linux on ARM.
- An 0xArchive API key in `OXARCHIVE_API_KEY` and network access to api.0xarchive.io, for downloading data and analyzing a trader. Free keys read the last 30 days. Once an account is 30 days old, that window ends yesterday (UTC). Downloading enough data for the default study needs a paid plan. Data already on disk is reused.

```bash
pip install "0xarchive-backtest[curated]==0.3.2"
0xbt --version
```

## Example

> Does a funding flip predict a reversal on BTC?

The study writes the claim down first, then runs two versions through the engine. The better one returned 60% after costs, and the engine still rejected it: signal values from random earlier dates matched or beat its Sharpe in 2 of 10 runs, and the limit is 5%.

Read the [study](example/STUDY.md), the [strategy](example/funding_flip.py) and the [full report](example/card.md). None of them needs an API key.

## Limits

- Hyperliquid core perpetuals only, in one-minute rows. Prices start March 22, 2025, liquidations December 22, 2025, and order activity March 10, 2026.
- No order book or liquidation-level data, so slippage uses a fixed setting (2 bps unless changed).
- No live orders. Paper trading only.

## Source

Engine, tests and examples: https://github.com/0xArchiveIO/0xarchive-quant
