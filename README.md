<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/readme/hero-dark.svg">
  <img alt="0xArchive backtest skill: reverse engineer any trader, test any idea. A strategy's equity curve beating 12 random books." src="assets/readme/hero-light.svg" width="800">
</picture>

<a href="https://github.com/0xArchiveIO/0xarchive-quant/actions/workflows/engine.yml"><img alt="engine tests" src="https://img.shields.io/github/actions/workflow/status/0xArchiveIO/0xarchive-quant/engine.yml?branch=main&style=flat-square&label=tests&labelColor=3a3a37"></a> <a href="https://pypi.org/project/0xarchive-backtest/"><img alt="PyPI: 0xarchive-backtest" src="https://img.shields.io/pypi/v/0xarchive-backtest?style=flat-square&label=pypi&labelColor=3a3a37&color=21C55E"></a> <img alt="license: MIT" src="https://img.shields.io/badge/license-MIT-21C55E?style=flat-square&labelColor=3a3a37"> <img alt="works with: Claude Code · Codex" src="https://img.shields.io/badge/works_with-Claude_Code_·_Codex-21C55E?style=flat-square&labelColor=3a3a37"> <img alt="engine: Rust" src="https://img.shields.io/badge/engine-Rust-21C55E?style=flat-square&labelColor=3a3a37"> <img alt="data: Hyperliquid · Lighter" src="https://img.shields.io/badge/data-Hyperliquid_·_Lighter-21C55E?style=flat-square&labelColor=3a3a37">

[Install](#install) · [How it works](#how-it-works) · [The verdict](#the-verdict) · [Showcases](#showcases) · [Market data skill](#market-data-skill-0xarchive) · [Docs](https://docs.0xarchive.io)

</div>

Hand your coding agent a wallet, a trading idea, a Pine script, a paper or someone else's backtest. It comes back the way a careful quant desk would: a spec, the cheapest evidence first, a backtest with every cost in, and a verdict read off fixed rules, with a receipt anyone can rerun.

```text
/0xarchive-backtest is 7-day momentum on the top 25 perps real, or luck?
```

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/readme/card-dark.png">
  <img alt="A gauntlet report card for momentum.py: verdict holds out of sample, deflated Sharpe 0.93 over 4 tries, short of the 0.95 bar." src="assets/readme/card-light.png" width="800">
</picture>

</div>

## Highlights

- **Reverse engineer any trader.** Pull a wallet's fills, profile its style, ask whether it was skill or luck, and score candidate rules by how much of the book they reproduce.
- **Every try counted.** A trial ledger records every backtest the agent runs, and the deflated Sharpe counts all of them, so the tenth tweak can't pass as the first.
- **Every clock checked.** The gauntlet reruns the winner with its clock moved through one cycle, six times by default, and flags a result that flips when the rule checks a few hours later.
- **The holdout stays sealed.** The last months of data can't be read until one candidate is committed, once.
- **A verdict from fixed rules,** never the agent's mood: costs, nulls, out of sample, walk-forward, deflated Sharpe, sealed holdout.
- **Receipts.** A deterministic Rust engine: the same strategy, data and parameters give the same result hash on every machine.
- **Your data, your key.** `0xbt data pull` builds a minute dataset of Hyperliquid perps from the 0xArchive API: prices, taker flow, funding, open interest, liquidations and order activity.

## Install

```bash
# Claude Code: both skills, as one plugin
claude plugin marketplace add 0xArchiveIO/0xarchive-quant
claude plugin install 0xarchive@0xarchive-quant

# The engine: prebuilt for macOS, Linux and Windows (Python 3.12+)
pip install "0xarchive-backtest[curated]"

# Data, with your key
export OXARCHIVE_API_KEY="0xa_your_api_key"
0xbt data pull --markets BTC,ETH,SOL --from 2025-06 --to 2026-09
```

Then ask with `/0xarchive:0xarchive-backtest`. Free keys read the last 30 days and, from November 23, 2026, after an account's first 30 days, only through yesterday (UTC); longer backtests need a [paid plan](https://www.0xarchive.io/pricing). To look at the data before signing up, download the [free week on Hugging Face](https://huggingface.co/datasets/0xArchive/hyperliquid-lighter-market-data-sample): Hyperliquid and Lighter trades, order books, funding, open interest and liquidations as Parquet, no key needed.

<details>
<summary>Codex, or Claude Code without the plugin</summary>

```bash
git clone https://github.com/0xArchiveIO/0xarchive-quant.git
mkdir -p .claude/skills      # Codex: .agents/skills
cp -R 0xarchive-quant/skills/backtest .claude/skills/0xarchive-backtest
```

Then ask with `/0xarchive-backtest` in Claude Code or `$0xarchive-backtest` in Codex.

</details>

## How it works

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/readme/flow-dark.png">
  <img alt="Five steps: hand it anything, spec first, a sealed study, the gauntlet, verdict and build." src="assets/readme/flow-light.png" width="800">
</picture>

</div>

The skill routes what you hand it, writes the spec before any run, and keeps every run in a study whose last months stay sealed. A few things to ask:

| Ask | What happens |
|---|---|
| "reverse engineer 0x..." | Pulls the wallet's position changes, profiles its style, runs its book through the engine, tests skill against luck, and scores candidate rules by how much of the book they reproduce |
| "does a funding flip predict a reversal?" | Writes the claim as a spec with a kill condition, runs an event study, then a strategy through the gauntlet |
| "port this Pine script" | Ports it to the strategy API, checks the port bar by bar, then tests it |
| "audit backtest.py" | Lists lookahead, survivorship, cost and fill problems line by line, then reruns it honestly |
| "find me something in cross-sectional momentum" | A declared search with a trial budget, then one candidate committed to the sealed holdout |

## The verdict

Every study ends on one rung, the first whose rule fails. The rules are code in the engine, not the agent's judgment.

| Rung | Verdict | Reached when |
|---|---|---|
| 1 | **loses after costs** | Sharpe at or below 0 after fees and funding |
| 2 | **fails nulls** | the flipped signal does as well, or over 5% of random or stale runs match it |
| 3 | **in-sample only** | the split or walk-forward Sharpe is at or below 0 |
| 4 | **holds out of sample** | the deflated Sharpe over every try is under 0.95 |
| 5 | **passes deflated Sharpe** | not yet tested on the sealed holdout |
| 6 | **passes sealed holdout** | the committed candidate made money on months nobody had seen |

Every gauntlet also runs the candidate on six clock phases. A winner that loses on any of them carries a **clock luck** note on its card, with the range of returns, whatever its rung.

## Showcases

**Is momentum real?** The engine's 7-day momentum over the top 25 perps, 2025-03 to 2026-07: Sharpe 2.43 after costs, alpha 41% a year against BTC, no random or stale null matched it, Sharpe 1.81 out of sample. Verdict **holds out of sample**: over four tries its deflated Sharpe is 0.93, and the card says the best setting is a peak, not a plateau. Result hash `b006441fde024786`.

**Can it find a trader's rules?** A test where the answer is known: a book of 297 position changes across 10 markets, made by one of the engine's example strategies and written in the API's wallet format. Mirrored through the engine and scored against two candidates:

| Candidate | Same side as the trader | Daily return correlation |
|---|---|---|
| The rules that made the book | 100% of held hours | 0.97 |
| An unrelated strategy | 2.5% | -0.02 |

The mirror's random and stale nulls redraw at the trader's own holding period (detected: 168 hours), so "skill or luck" compares like with like.

[examples/hyperliquid-backtest](examples/hyperliquid-backtest/) runs one toy BTC strategy and fills every order against a stored 20-level Hyperliquid L2 book. On 342 simulated fills over 29 days, P&L was -$8,571.25 at mid, -$9,207.12 after walking the visible book and -$16,898.19 after modeled taker fees. One Python script, a free API key and about 347 credits.

[examples/hyperliquid-queue-replay](examples/hyperliquid-queue-replay/) follows one Hyperliquid SOL ask through the queue from L4 order-level data: 25 cancels, 3 ALO inserts and 6 fills ahead of it before it filled 4.69 seconds after joining. The rebuilt book matched the API's full book at all 7 checks, and the script stops on out-of-order events or references to orders it never saw.

[examples/hyperliquid-queue-estimators](examples/hyperliquid-queue-estimators/) compares nine rules for tracking the size ahead of a resting Hyperliquid order with the actual size, rebuilt from L4 data. Each starts from the true size ahead, then sees the total size at that price and side once per block and the traded size matched to order changes. Across 18 ten-minute BTC, ETH and SOL windows, the lowest average error was 11.3% of the other orders' size at the price. In later blocks less than 400 ms after joining, 26.9% of adds at a tracked order's price landed ahead of it, counting each add once per tracked order.

[examples/hyperliquid-fill-rules](examples/hyperliquid-fill-rules/) tests four backtest fill rules on real resting orders. It followed 743,906 Hyperliquid orders through L4 order-level data, of which 11,110 filled. Counting a fill whenever a trade reached the price claimed 96,674. Waiting for a trade at a worse price found 27% of the real fills by the end of the block in which they happened. Two rules that track the queue found 87% and 90%, and more than one in five of their claims was wrong.

[examples/jesse-hyperliquid-history](examples/jesse-hyperliquid-history/) writes Hyperliquid one-minute candles in the CSV format Jesse's Custom Data import reads, so Jesse can backtest Hyperliquid past the 5,000 candles Hyperliquid's own API keeps. Jesse 3.7.5's CSV check accepted all 876,596 candles from April 2025 to November 2026, and an unmodified Jesse backtest ran on them. The default 29-day export costs about 5 credits.

[examples/hyperliquid-flow-signal-batches](examples/hyperliquid-flow-signal-batches/) runs one flow trigger on a day of Hyperliquid BTC trades two ways: after every trade, and once per execution millisecond. On December 16, 2026 (UTC), 23 of 514 per-trade signals at $1M (4.5%) had no same-side signal at that timestamp's close, and shuffling the trades inside each timestamp changed the per-trade signal sequence in 172 of 200 trials and the grouped one in none.

[examples/survivorship-bias](examples/survivorship-bias/) compares two equal-weight baskets of Hyperliquid core perps from January 1 through December 19, 2026. Excluding 20 later-delisted contracts improved gross return from -48.20% to -47.68% and reduced maximum drawdown by 0.21 percentage points.

[examples/nautilus-late-trade-false-fill](examples/nautilus-late-trade-false-fill/) replays Hyperliquid BTC executions in NautilusTrader with the trade arriving before or after its book update, the case reported in issue [#6000](https://github.com/nautechsystems/nautilus_trader/issues/6000). On 2.0.0rc11, a 0.05335 BTC test order that should have stayed in the queue filled in full when the book update arrived first; on 1.231.0 it did not fill in any of five arrival sequences. On 2.0.0rc11 with a 69 ms gap, all 51 executions in one hour of December 20, 2026 (UTC) that met the replay condition had their test order filled in the simulation with the book update first and none with the trade first. One notebook, estimated at 325 credits; Free keys read the most recent 30 days, Build and above the full retained archive.

[examples/hyperliquid-lighter-funding-vs-costs](examples/hyperliquid-lighter-funding-vs-costs/) prices both sides of a funding spread trade between Hyperliquid and Lighter against stored order books, with settled funding and taker fees. Across BTC, ETH, SOL, HYPE and XRP from January 30 to December 21, 2026, at $10,000 a leg, the mean result was -8.2 bps after 7 days and -2.7 bps after 30, and 44% of 30-day entries ended positive. One notebook, about 9,000 credits, Build and above for its fixed window.

## Market data skill: 0xarchive

The original skill: one authenticated request to one live market-data answer, with no runtime dependency beyond `curl` and `jq`.

0xArchive is granular market data infrastructure for two venues: Hyperliquid and Lighter. Hyperliquid includes core perps, HIP-3 builder perps, HIP-4 outcome markets, and Hyperliquid Spot; HIP-3, HIP-4, and Spot stay under the Hyperliquid namespace. Lighter has two deployments: mainnet (`/v1/lighter`) and Robinhood Chain (`/v1/rh-lighter`, USDG-quoted perps and spot such as `AAPL-USDG`). Account positions are available on Hyperliquid core, HIP-3, and both Lighter deployments.

Use this skill when Claude Code, ChatGPT Codex, or another local skill-capable coding agent needs the fastest route from `X-API-Key` to one live market-data answer. Use [AI Clients](https://docs.0xarchive.io/ai-clients) to choose between skills, MCP, CLI, markdown docs, `llms.txt`, OpenAPI, and other Claude Code or ChatGPT Codex routes.

The Claude Code plugin from [Install](#install) already includes it as `/0xarchive:0xarchive`. To add it on its own:

```bash
git clone https://github.com/0xArchiveIO/0xarchive-quant.git

# Claude Code: project skill
mkdir -p .claude/skills/0xarchive
cp 0xarchive-quant/skills/query/SKILL.md .claude/skills/0xarchive/SKILL.md

# ChatGPT Codex: repo-scoped skill
mkdir -p .agents/skills/0xarchive
cp 0xarchive-quant/skills/query/SKILL.md .agents/skills/0xarchive/SKILL.md

export OXARCHIVE_API_KEY="0xa_your_api_key"
```

For a skill available in every project, copy it to `~/.claude/skills/0xarchive/` (Claude Code) or `~/.agents/skills/0xarchive/` (ChatGPT Codex) instead. With OpenClaw: `openclaw install 0xarchive`.

### First answer

The skill is named `0xarchive`. How you call it depends on the client:

| Client | Call it with | Example |
| --- | --- | --- |
| Claude Code | `/0xarchive` | `/0xarchive BTC funding rate` |
| ChatGPT Codex CLI or IDE extension | `$0xarchive`, or pick it from `/skills` | `$0xarchive BTC funding rate` |

Both clients can also load the skill on their own when a request matches its description, so a plain question such as "What is the BTC funding rate on Hyperliquid?" works too.

Expected result: current or recent 0xArchive market data, or a direct auth/configuration error.

### Agent Integration Requirements

| Agent surface | Requirement | Setup mechanic |
| --- | --- | --- |
| Claude Code | Local skills enabled | Copy the skill into `.claude/skills/0xarchive` |
| ChatGPT Codex | ChatGPT Codex with skills enabled | Copy the skill into `.agents/skills/0xarchive` in the target repo, or into `~/.agents/skills/0xarchive` for every repo |
| Both coding agents | `OXARCHIVE_API_KEY`, `curl`, and `jq` | Ask one question first, then expand into CLI, MCP, SDKs, or Data Catalog exports |
| OpenClaw | Optional install helper | `openclaw install 0xarchive` |
| No local skill support | Shell, MCP, or docs access | Use the CLI, MCP where supported, SDKs, `llms.txt`, OpenAPI, or markdown docs |

### Claude Code And ChatGPT Codex

Claude Code and ChatGPT Codex should both start from the same 0xArchive product truth: one authenticated request first, then expand into deeper tooling only after the result is concrete. Use this SKILL.md package directly in skill-capable clients. When a client does not support local skills, use the same API key through the CLI, SDKs, MCP where supported, [llms.txt](https://www.0xarchive.io/llms.txt), [OpenAPI](https://www.0xarchive.io/openapi.json), and markdown docs.

### Usage Examples

Shown in the Claude Code form. In ChatGPT Codex, write `$0xarchive` in place of `/0xarchive`.

| Command | What you get |
|---------|-------------|
| `/0xarchive BTC funding rate` | Current funding rate for BTC |
| `/0xarchive ETH 4h candles last week` | Historical OHLCV candles |
| `/0xarchive SOL liquidations last 24h` | Recent liquidation events |
| `/0xarchive xyz:SP500 trades last hour` | Hyperliquid HIP-3 trades |
| `/0xarchive system health` | Data quality status across venue APIs |
| `/0xarchive BTC open interest on Lighter` | Lighter open-interest history |
| `/0xarchive AAPL-USDG orderbook on Lighter Robinhood Chain` | Lighter on Robinhood Chain L2 order book |
| `/0xarchive positions for wallet 0x...` | Current Hyperliquid positions and account summary |
| `/0xarchive largest BTC longs` | Market-wide positions for one symbol, largest first |
| `/0xarchive HIP-4 outcome candles last day` | HIP-4 implied-probability OHLCV |
| `/0xarchive verify wallet 0x...` | SIWE sign-in for an existing wallet account |
| `/0xarchive moneyline odds for the next NFL game` | Each sports venue's prices for the game: implied probability, American odds, and the fee-inclusive price |
| `/0xarchive NVIDIA earnings filings and the xyz:NVDA reaction` | SEC EDGAR 8-Ks with their acceptance times, and the HIP-3 perp's move after each |

### Data Available

- **Orderbooks** -- Hyperliquid-family native L2 is capped at 20 levels per side. Lighter native L2 includes all served levels on both deployments; Lighter on Robinhood Chain order books begin August 22, 2026.
- **L4 Orderbooks** -- All-level user-attributed reconstruction, diffs, and checkpoints across Hyperliquid core, Spot, HIP-3, and HIP-4.
- **L3 Orderbooks** -- Lighter mainnet order-level snapshots with owner filtering, capped at 250 orders per side from March 5, 2026. Lighter on Robinhood Chain has no L3.
- **Orders** -- Order history with user attribution, order flow aggregation, and TP/SL history on Hyperliquid families, separate from the resting L4 book.
- **Trades** -- Fill-level rows. Per-fill Lighter trade rows begin January 17, 2025, exact starts vary by market, and maker/taker context is included where served. Lighter on Robinhood Chain trades begin June 26, 2026. Both Lighter deployments serve finalized trades up to `meta.finalized_through` and preliminary rows on `/recent`. HIP-3 trades begin October 13, 2025.
- **Candles** -- OHLCV aggregations from 1m to 1w where served. Hyperliquid candles begin March 22, 2025 at every interval, and over REST `1d` and `4h` bars go back further for most coins (BTC: February 26, 2023 and August 29, 2024). Lighter candles begin August 1, 2025; Lighter on Robinhood Chain candles begin June 26, 2026; HIP-4 implied-probability candles begin May 2, 2026; Hyperliquid Spot candles begin exactly 2025-03-22T10:50:00Z and accept a maximum limit of 10,000 with opaque cursors.
- **Funding Rates** -- Hyperliquid core at roughly one minute. HIP-3 begins February 16, 2026; Lighter begins August 25, 2025. Both update at roughly 10 seconds. Lighter on Robinhood Chain perps begin August 22, 2026. HIP-4 and Spot have no funding.
- **Open Interest** -- Hyperliquid core, HIP-3, Lighter, and HIP-4 outcome-side OI. HIP-3 begins February 16, 2026; Lighter begins August 25, 2025; Lighter on Robinhood Chain perps begin August 22, 2026; HIP-4 begins May 2, 2026 and updates at roughly 10 seconds.
- **Liquidations** -- Completed-event history on Hyperliquid and HIP-3; Lighter live-captured liquidation-event and aggregated-volume routes from June 10, 2026; Lighter on Robinhood Chain liquidations from June 26, 2026, the venue's first trade, with rows before August 22, 2026 backfilled from the venue's finalized export.
- **Account Positions** -- Open perp positions by Hyperliquid wallet or Lighter account index: current, as of any instant, hourly history, a fill-by-fill change log, account summaries, and market-wide positioning. Change logs begin May 25, 2025 (Hyperliquid core), October 13, 2025 (HIP-3), January 17, 2025 (Lighter mainnet), and June 26, 2026 (Lighter on Robinhood Chain). Billed like trades: one credit per 1,000 rows.
- **WebSocket** -- Live and replay support is channel-specific. Lighter orderbook, trades, open interest, and funding stream live on `wss://api.0xarchive.io/ws` for both deployments (`lighter_*` and `rh_lighter_*`); Lighter candles and L3 orderbooks are replay-only. L4 channels stream live and replay on Hyperliquid core, HIP-3, HIP-4, and Spot, and the full-depth order book channels (`orderbook_full`, `hip3_orderbook_full`) do the same on Hyperliquid core and HIP-3. HIP-4 order book and open interest channels are replay-only, and Spot TWAP is served over REST only. `GET /v1/capabilities` lists live and replay support per venue and data type.
- **Price History** -- Mark, oracle, and mid price over time
- **Freshness** -- Per-data-type lag and last-updated timestamps
- **Market Summary** -- Price, funding, OI, volume, and liquidations in one call
- **Data Quality** -- Coverage, latency, SLA, incidents
- **Sports Odds** -- Main game lines (moneyline, spread, total) matched across venues, one canonical event per game: leagues, venues and their coverage, events, each venue's prices now or at an instant, and every recorded price change over a window. Each venue's coverage starts at its `available_from` in `GET /v1/sports/venues`. Every plan, Free included.
- **SEC EDGAR Filings** -- SEC EDGAR filings from 1980-01-02 05:00 UTC, each with its acceptance time to the second (most filings accepted before 2002-04-29 carry SEC's midnight Eastern placeholder), each company's reported XBRL values as known at any past time (filings from 2009-04-15), the text of filings' documents (being loaded from SEC's daily feed archive, 1995-09-15 onward; the oldest day held is `available_from` in `GET /v1/capabilities`), and, for companies with a HIP-3 market, the perp's mid at acceptance and +5 minutes, +1 hour, +24 hours and the next US open (from 2026-02-16 16:57 UTC). Source: SEC EDGAR. For information only; not investment advice. Build plan and above.

### Data Catalog

For file-based historical pulls, use the [Data Catalog](https://www.0xarchive.io/data). It lets you search markets, choose datasets and dates, see a live quote, and export zstd-compressed Parquet. Lighter on Robinhood Chain exports use the exchange key `rh-lighter` with L2 order book, trades, funding, and open-interest data.

### Links

- [API Docs](https://docs.0xarchive.io)
- [Free sample on Hugging Face](https://huggingface.co/datasets/0xArchive/hyperliquid-lighter-market-data-sample)
- [Python SDK](https://github.com/0xArchiveIO/sdk-python)
- [TypeScript SDK](https://github.com/0xArchiveIO/sdk-typescript)
- [Rust SDK](https://github.com/0xArchiveIO/sdk-rust)
- [CLI](https://github.com/0xArchiveIO/0xarchive-cli)
- [MCP Server](https://docs.0xarchive.io/mcp-server)
- [Examples](https://github.com/0xArchiveIO/examples)

### Requirements

- An 0xArchive API key from [signup](https://www.0xarchive.io/signup)
- `curl` and `jq` available in your shell

### Next Paths

- First authenticated route: [Quick Start](https://docs.0xarchive.io/quickstart)
- Skill/MCP/agent choice: [AI Clients](https://docs.0xarchive.io/ai-clients)
- CLI for Claude Code, ChatGPT Codex, and other shell-first agent work: [CLI docs](https://docs.0xarchive.io/cli)
- Plans and limits: [Pricing](https://www.0xarchive.io/pricing)
- Status and changes: [Status](https://www.0xarchive.io/status), [Changelog](https://www.0xarchive.io/changelog)

## License

MIT, including the backtest engine.
