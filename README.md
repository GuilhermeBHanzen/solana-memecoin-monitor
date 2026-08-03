# Solana Memecoin Monitor

**Statistically-grounded, read-only monitoring toolkit for Solana memecoins.**
Five independent scripts that scan, score and screen tokens using signals validated
on 144K+ mints and 200K+ token-days of on-chain data — no auto-trading, no custody,
no execution keys.

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Read-only](https://img.shields.io/badge/mode-read--only-critical.svg)](#-disclaimer)
[![No custody](https://img.shields.io/badge/custody-none-lightgrey.svg)](#-disclaimer)

---

## Why this exists

Memecoin trading tools usually fall into two camps: black-box "signal" bots that promise
alpha with no evidence, or sniper bots that just automate buying fast. This project takes
a third path — **treat every signal as a hypothesis and test it on real data before
trusting it.**

Two questions were tested cross-sectionally, walk-forward, survivorship-bias-free, over
**19 months / 144,290 unique Solana mints / 203,028 token-days**:

1. **Is there a statistical edge on the *entry*?** (buy signal)
2. **Is there a statistical edge on the *exit*?** (defensive/risk signal)

The answer shaped every threshold in this repo — see [Key Findings](#key-findings--the-research-behind-the-thresholds) below.

## What this is *not*

- ❌ Not a trading bot — **no wallet, no private key, no swap execution anywhere in this repo**
- ❌ Not a "buy signal" generator — every script prints candidates/context, never a call to action
- ❌ Not financial advice — see [Disclaimer](#disclaimer)

## Architecture

```
                          ┌─────────────────────────────────────────┐
                          │              DATA SOURCES                │
                          │  DexScreener · CoinGecko · Binance Fut.  │
                          │  alternative.me · Dune Analytics · GMGN  │
                          └───────────────────┬───────────────────────┘
                                              │ HTTP (free tiers + gmgn-cli read-only)
              ┌───────────────┬──────────────┼──────────────┬───────────────┐
              │               │              │              │               │
     ┌────────▼───────┐ ┌────▼───────┐ ┌────▼───────┐ ┌────▼─────────┐    │
     │ volume_scanner  │ │ narrative_ │ │  crash_    │ │   filter_    │    │
     │      .py        │ │ monitor.py │ │ monitor.py │ │ optimizer.py │    │
     │                  │ │            │ │            │ │              │    │
     │ discovers <6h-   │ │ heat by    │ │ market-wide│ │ per-mint     │    │
     │ old tokens with  │ │ narrative  │ │ Risk Score │ │ 3-gate       │    │
     │ momentum via     │ │ cluster +  │ │ (0-100)    │ │ defensive    │    │
     │ DexScreener      │ │ crash risk │ │ from 8 wtd │ │ screen       │    │
     │ discovery        │ │ per mint   │ │ indicators │ │ (rug/exit/   │    │
     │                  │ │            │ │            │ │ crash)       │    │
     └────────┬─────────┘ └─────┬──────┘ └─────┬──────┘ └──────┬───────┘    │
              │                 │              │               │            │
              └────────┬────────┴──────┬───────┴───────────────┘            │
                       │                │                                    │
                       ▼                ▼                                    │
              ┌──────────────────────────────┐        ┌─────────────────────▼──┐
              │   Telegram push (optional)    │◄───────┤   telegram_bot.py      │
              │  console log always; alert    │        │  long-poll: user sends │
              │  only if TELEGRAM_* set       │        │  mint → runs            │
              └──────────────────────────────┘        │  filter_optimizer.py   │
                                                        │  → replies the screen   │
                                                        └─────────────────────────┘

  state/history persisted locally as JSON in data/narrativa/ — no database, no server
```

Every script is a standalone CLI. Nothing writes to a wallet, nothing calls a DEX router,
nothing holds a private key. `gmgn-cli` is used strictly in `--raw` **read-only** query
mode (holders, security flags, price context) — never in swap/cooking mode.

## Features

| Script | Purpose | Data sources | Output |
|---|---|---|---|
| **`volume_scanner.py`** | Discovers tokens **<6h old** gaining momentum before they hit "trending" lists | DexScreener (boosts + latest profiles, free) + gmgn-cli quality check on hits | Console table + optional Telegram alert |
| **`narrative_monitor.py`** | Tracks heat across curated narrative clusters (AI agents, dogs, PolitiFi, DePIN, gaming, RWA...); flags crash risk per mint | DexScreener (free) + gmgn-cli (read-only) + Dune (on-demand, single mint) | `scan` / `risk <mint>` / 24-7 `loop` |
| **`crash_monitor.py`** | Composite **market-wide Risk Score (0-100)** from Fear&Greed, BTC/SOL 7d momentum, funding rates, open interest, dominance shift, total mcap change | alternative.me, CoinGecko, Binance Futures (all free, no key) | Score + level (LOW→EXTREME) + Telegram alert ≥50 |
| **`filter_optimizer.py`** | Per-mint **3-gate defensive screen**: not-a-rug, exit is executable, no active sell-flow surge | Reuses `narrative_monitor` (DRY) + Dune (on-demand) | PASS/FAIL per gate with reasons |
| **`telegram_bot.py`** | Long-poll Telegram bot: send a mint, get the `filter_optimizer.py` screen back | Telegram Bot API + subprocess to `filter_optimizer.py` | Chat reply (never "buy X") |

Every script ends its output with an explicit **read-only disclaimer** — the tools present
context and gates, the human makes every decision.

## Key Findings — The Research Behind The Thresholds

Before writing a single monitor, the underlying hypotheses were tested on real Solana DEX
data (Dune `dex_solana.trades`), cross-sectionally and walk-forward, with survivorship bias
removed by construction (denominator = tokens *alive* at time *t*, not tokens that "made it").

### 1. Base-rate mortality is brutal — and this is *before* any strategy is applied

> **93.6% of tokens that reach ≥$1M/day volume are dead within a week.**
> 97.6% of all mints appear in exactly one weekly snapshot (median lifetime = 1 week).

*(144,290 unique mints, 203,028 token-days, 19 months: 2025-01 → 2026-07, ≥$1M/day universe)*

This is the base rate `crash_monitor.py` and `filter_optimizer.py` are built against — not
a scare stat, the actual denominator every position is drawn from.

### 2. Entry timing has no measurable statistical edge → **NO-GO**

Ranked every token alive at time *t* by 8 candidate features (age, log-volume, momentum,
volatility, volume acceleration, net-flow...), computed Spearman IC with 95% CI and t-stats,
walk-forward, post 6% round-trip fee, across 78 weekly snapshots.

- Highest-IC feature (`age`, IC=+0.63, t=87) turned out to be a **survivorship artifact**:
  IC(age → survival) ≈ IC(age → return), i.e. it predicts "hasn't died yet," not return.
- Top decile of the strongest feature still lost **−51%/week post-fee.**
- Genuine microstructure signals (1-period momentum, net-flow) were statistically ~zero.

**Conclusion: no cross-sectional entry signal survives fees.** This is why none of these
tools claim a "buy" signal — `volume_scanner.py` and `narrative_monitor.py` surface
*candidates for the user to evaluate*, not calls.

### 3. Exit/defense *does* have a real, generalizing signal

A sell-flow surge signal (`net_outflow_z`: a token's daily net-outflow z-scored against
its own trailing 14-day baseline) was tested for whether it predicts worse-than-baseline
forward drawdown — first on 33 hand-curated tokens, then **generalized out-of-sample on
979 independently-selected mints** (965 with usable data, 235,094 token-days, 12 months),
with a placebo test (random-day shuffle) as a null-hypothesis control:

| Horizon | Median forward return, surge vs. baseline | Placebo null (95%) | P(drawdown > 20%) surge vs. baseline | Tokens negative |
|---|---|---|---|---|
| 1 day | **−2.8%** | ±0.1% (real effect 25× outside null) | **8.0% vs 2.4%** (3.3×) | 699/801 (87%) |
| 3 days | **−2.7%** | ±0.2% | **17.7% vs 9.9%** (1.8×) | 617/794 (78%) |
| 7 days | **−3.4%** | ±0.4% | **31.5% vs 23.9%** | 574/789 (73%) |

All three verdict checks pass: the effect is statistically significant, the placebo control
confirms it isn't noise (10–25× outside the null band), and the direction is consistent
across 73–87% of tokens. A companion sell-share signal (`sell_share > 0.60`) was tested the
same way and found to add **no** predictive value (lift ≈ 0) — it was dropped.

**This is the signal that powers `net_outflow_z` in `narrative_monitor.py risk`, the crash
gate in `filter_optimizer.py`, and the Risk Score composition in `crash_monitor.py`.** It's
explicitly a risk-reduction signal, not an alpha generator — the honest framing carried
through every script's disclaimer text.

Full write-up with the complete statistical design (IC methodology, confidence intervals,
placebo construction, generalization test) is in [`docs/methodology.md`](docs/methodology.md).

## Quick start

```bash
git clone https://github.com/GuilhermeBHanzen/solana-memecoin-monitor.git
cd solana-memecoin-monitor
pip install -r requirements.txt        # requests, python-dotenv
npm install -g gmgn-cli                # read-only GMGN queries (holders/security)
cp .env.example .env                   # fill in what you need (see below)
```

**Environment variables** (`.env`, see [`.env.example`](.env.example)):

| Variable | Required by | Notes |
|---|---|---|
| `DUNE_API_KEY` | `narrative_monitor.py risk`, `filter_optimizer.py` | Dune Analytics query execution (single-mint, on-demand — small credit cost per call) |
| `TELEGRAM_BOT_TOKEN` | `crash_monitor.py`, `narrative_monitor.py loop`, `volume_scanner.py`, `telegram_bot.py` | Create via [@BotFather](https://t.me/BotFather); required for `telegram_bot.py`, optional (push alerts) for the monitors |
| `TELEGRAM_CHAT_ID` / `TELEGRAM_USER_ID` | same as above | Destination chat for push alerts; not needed for `telegram_bot.py` (replies to whoever messages it) |

No `.env` variables at all → every script still runs, just console-only (no Telegram push).

> `narrative_monitor.py scan`/`loop` reads a curated token dictionary at
> `data/narrativa/dicionario_v1_membros.csv` (columns: `mint,label,symbol`) that isn't
> included in this repo — curate your own narrative clusters in that format to use those
> commands. `narrative_monitor.py risk <mint>` and `filter_optimizer.py <mint>` work on any
> mint without it.

## Usage

```bash
# discover fresh (<6h) tokens with momentum before they trend
python scripts/volume_scanner.py                    # one-shot
python scripts/volume_scanner.py --loop --interval 300

# narrative heat across clusters, or risk context for one mint
python scripts/narrative_monitor.py scan
python scripts/narrative_monitor.py scan --cluster "AI-agents 2024"
python scripts/narrative_monitor.py risk <MINT>
python scripts/narrative_monitor.py loop --interval 900

# market-wide crash risk score
python scripts/crash_monitor.py
python scripts/crash_monitor.py --loop --interval 3600
python scripts/crash_monitor.py --history

# 3-gate defensive screen on one mint
python scripts/filter_optimizer.py <MINT>

# Telegram bot: send a mint, get the defensive screen back
python scripts/telegram_bot.py
```

Full flag/behavior reference: [`docs/api-reference.md`](docs/api-reference.md).
System design and data flow: [`docs/architecture.md`](docs/architecture.md).

## Tech stack

Pure Python 3.10+, stdlib `urllib` for HTTP (zero heavyweight dependencies in the monitors
themselves — `requests`/`pandas`/`numpy` are used elsewhere in the parent research pipeline
but not required by these 5 scripts). No database — state is flat JSON under
`data/narrativa/`. No framework, no server, no queue. Everything runs as a foreground or
`--loop` CLI process.

## Project structure

```
.
├── scripts/
│   ├── volume_scanner.py
│   ├── narrative_monitor.py
│   ├── crash_monitor.py
│   ├── filter_optimizer.py
│   └── telegram_bot.py
├── docs/
│   ├── architecture.md
│   ├── methodology.md
│   └── api-reference.md
├── .env.example
├── CHANGELOG.md
└── LICENSE
```

## Disclaimer

This software is provided for informational and research purposes only. **Nothing in this
repository is financial advice, and nothing in it places, signs, or executes a trade.**
Every script is read-only: it queries public/free market data APIs and prints context —
candidates, risk scores, gate pass/fail — for a human to evaluate. There is no wallet
integration, no private key handling, and no automated buy/sell path anywhere in this
codebase. Cryptocurrency trading, and memecoin trading in particular, carries a very high
risk of loss — see [Key Findings](#key-findings--the-research-behind-the-thresholds) above
for the actual base-rate mortality this project measured. Use at your own risk.

## License

[MIT](LICENSE) © Guilherme Hanzen
