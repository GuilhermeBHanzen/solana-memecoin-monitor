# API Reference

CLI reference for all five scripts, plus the environment variables and external services
they use. All scripts are run with `python scripts/<name>.py [args]` from the repo root.

## Environment variables

Read from `.env` in the repo root (see [`.env.example`](../.env.example)). Every variable
is optional at the process level — a script with a missing variable degrades gracefully
(skips Telegram push, skips the Dune-backed gate) rather than crashing, except where noted.

| Variable | Used by | Effect if unset |
|---|---|---|
| `DUNE_API_KEY` | `narrative_monitor.py risk`, `filter_optimizer.py` | `net_outflow_z` unavailable; `filter_optimizer.py` falls back to an unvalidated gmgn sell/buy-ratio proxy |
| `TELEGRAM_BOT_TOKEN` | `volume_scanner.py`, `narrative_monitor.py loop`, `crash_monitor.py`, `telegram_bot.py` | No Telegram push (console-only); **`telegram_bot.py` refuses to start** |
| `TELEGRAM_CHAT_ID` / `TELEGRAM_USER_ID` | `volume_scanner.py`, `narrative_monitor.py loop`, `crash_monitor.py` | No Telegram push (console-only) |

## `volume_scanner.py`

Discovers Solana tokens under 6 hours old with early momentum.

```bash
python scripts/volume_scanner.py                       # single scan
python scripts/volume_scanner.py --loop                # loop, default interval 300s
python scripts/volume_scanner.py --loop --interval 120  # custom interval (seconds)
```

**Filters (fixed, not CLI-configurable):**

| Constant | Value | Meaning |
|---|---|---|
| `MAX_AGE_MIN` | 360 | candidate must be <6h old |
| `MIN_LIQ_USD` | $5,000 | minimum pool liquidity |
| `MIN_VOL1H_USD` | $1,000 | minimum 1h volume |
| `MOMENTUM_TH` | 1.5× | `vol1h / (vol6h/6)` threshold to trigger a quality check |
| `MIN_HOLDERS` | 30 | quality-check gate |
| `MAX_TOP10` | 40% | quality-check gate (top-10 holder concentration) |

**State:** `data/narrativa/volume_scanner_state.json`
**Exit:** never — `--loop` runs until interrupted (Ctrl+C); single-scan mode returns after one pass.

## `narrative_monitor.py`

```bash
python scripts/narrative_monitor.py scan [--cluster "<label>"]
python scripts/narrative_monitor.py risk <MINT>
python scripts/narrative_monitor.py loop [--interval SECONDS] [--once]
```

- **`scan`** — heat per narrative cluster (from `data/narrativa/dicionario_v1_membros.csv`,
  not included — see main README), plus quality-filtered candidates within the hottest
  cluster (or `--cluster` if given). Filters: liquidity > $15k, holders > 80, top-10 < 30%,
  age > 5min, renounced + not honeypot.
- **`risk <MINT>`** — pulls 14 days of buy/sell flow for `MINT` from Dune, computes
  `net_outflow_z`, and reports the validated crash-probability context alongside swing
  context (age, mcap, volume, liquidity, intraday buy/sell pressure). Levels: `ok` (z<2.0),
  `WARN` (≥2.0), `HOT` (≥2.5), `CRIT` (≥3.0).
- **`loop [--interval SECONDS] [--once]`** — default interval 900s. Zero-Dune: heat is
  tracked via a rolling 7-day baseline built from repeated free DexScreener polls
  (`data/narrativa/loop_state.json`), falling back to an intraday acceleration proxy until
  ≥6 readings spanning ≥24h have accumulated. When a cluster goes "hot"
  (heat ≥2× baseline), also searches DexScreener for new tokens matching that narrative and
  logs them to `volume_scanner_state.json`'s shared `narrative_discoveries` field. "Warming"
  clusters (≥1.3×, <2× baseline) are logged to console only, never pushed to Telegram.
  `--once` runs a single iteration instead of looping (useful for cron/testing).

**State:** `data/narrativa/loop_state.json`, shared writes to `volume_scanner_state.json`

## `crash_monitor.py`

```bash
python scripts/crash_monitor.py                          # single scan
python scripts/crash_monitor.py --loop                   # loop, default interval 3600s
python scripts/crash_monitor.py --loop --interval 1800    # custom interval
python scripts/crash_monitor.py --history                 # print last 10 readings, no scan
```

Computes a composite Risk Score (0–100) from 8 weighted indicators (see
[`docs/architecture.md`](architecture.md) for the weight table). Risk bands:

| Score | Level | Emoji |
|---|---|---|
| <30 | LOW | 🟢 |
| <50 | MODERATE | 🟡 |
| <65 | ELEVATED | 🟠 |
| <80 | HIGH | 🔴 |
| ≥80 | EXTREME | 🔴🔴 |

Telegram alert fires automatically once score ≥50, if `TELEGRAM_BOT_TOKEN` and a chat ID
are configured.

**State:** `data/narrativa/crash_monitor_state.json`

## `filter_optimizer.py`

```bash
python scripts/filter_optimizer.py <MINT>
```

Runs a 3-gate defensive screen on a single mint and prints PASS/FAIL with reasons for each:

1. **NOT-A-RUG** — renounced mint+freeze, not honeypot, top-10 concentration < 30%
   (informational, not a hard fail, above 50,000 holders — that's CEX/LP custody), sell
   tax < 10%.
2. **EXIT-IS-EXECUTABLE** — liquidity ≥ $15,000, 24h volume ≥ $50,000.
3. **NO ACTIVE CRASH SIGNAL** — `net_outflow_z < 2.5` (validated, out-of-sample — see
   [`docs/methodology.md`](methodology.md)). Falls back to an unvalidated gmgn
   sell/buy-ratio proxy when Dune has no coverage for the pair (clearly labeled as such
   in the output).

Exit codes: prints to stdout only; does not set a non-zero exit code on FAIL (this is a
screen, not a CI gate).

## `telegram_bot.py`

```bash
python scripts/telegram_bot.py
```

Long-polls the Telegram `getUpdates` endpoint. On any message containing a valid base58
Solana address (32–44 chars), runs `filter_optimizer.py <mint>` as a subprocess (300s
timeout) and replies with its stdout, truncated to 4,000 characters. Any message without a
recognizable mint gets a static help reply. Requires `TELEGRAM_BOT_TOKEN` — refuses to
start without it (does not fabricate or prompt for a token).

Runs until interrupted (Ctrl+C). No CLI flags.

## External services used

| Service | Auth | Used by |
|---|---|---|
| [DexScreener](https://docs.dexscreener.com/) | none (free) | `volume_scanner.py`, `narrative_monitor.py` |
| [CoinGecko](https://www.coingecko.com/en/api) | none (free tier) | `crash_monitor.py` |
| Binance Futures (public endpoints) | none | `crash_monitor.py` |
| [alternative.me Fear & Greed](https://alternative.me/crypto/fear-and-greed-index/) | none | `crash_monitor.py` |
| Dune Analytics | `DUNE_API_KEY` | `narrative_monitor.py risk`, `filter_optimizer.py` |
| GMGN (via `gmgn-cli`, read-only `--raw` mode) | handled by `gmgn-cli`'s own config, not this repo's `.env` | `volume_scanner.py`, `narrative_monitor.py`, `filter_optimizer.py` |
| Telegram Bot API | `TELEGRAM_BOT_TOKEN` | all five scripts (optional except `telegram_bot.py`) |
