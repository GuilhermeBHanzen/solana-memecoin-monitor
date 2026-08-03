# Architecture

## Design principles

1. **Read-only by construction.** No script in this repo imports a wallet library, holds a
   private key, or calls a swap/router endpoint. `gmgn-cli` is invoked only in `--raw`
   query mode (`token info`, `token security`) — never `gmgn-swap` or `gmgn-cooking`.
2. **Stateless network calls, stateful local snapshots.** Every HTTP call is a plain GET/POST
   with no session; continuity between runs (e.g. 7-day narrative baselines, crash-score
   history) is kept in small JSON files under `data/narrativa/`, read at start and
   rewritten at the end of each scan.
3. **Free-tier first, paid API on-demand only.** DexScreener, CoinGecko, Binance Futures,
   and alternative.me require no key and are polled freely. Dune Analytics (paid credits)
   is only ever queried for a **single mint's 14-day flow**, and only when the user
   explicitly asks for `risk <mint>` or runs `filter_optimizer.py <mint>` — never in a
   background loop.
4. **Every output ends with the same disclaimer.** All five scripts share the same
   `DISCLAIMER` string: no orders, no auto buy/sell, no execution key — the tool prints
   context, the user decides.

## Data flow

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
     └────────┬─────────┘ └─────┬──────┘ └─────┬──────┘ └──────┬───────┘    │
              │                 │              │               │            │
              └────────┬────────┴──────┬───────┴───────────────┘            │
                       │                │                                    │
                       ▼                ▼                                    │
              ┌──────────────────────────────┐        ┌─────────────────────▼──┐
              │   Telegram push (optional)    │◄───────┤   telegram_bot.py      │
              └──────────────────────────────┘        └─────────────────────────┘
```

## Module breakdown

### `volume_scanner.py`
- **Discovery**: DexScreener `token-boosts/top` + `token-profiles/latest`, filtered to
  `chainId=solana`, deduplicated by mint.
- **Filter (free)**: age < 6h, liquidity > $5k, 1h volume > $1k, momentum
  (`vol1h > 1.5× vol6h/6`).
- **Quality check (paid-adjacent, gmgn-cli)**: only run on tokens that already pass the
  free filters — holders > 30, top-10 concentration < 40%, not renounced-false, not
  flagged honeypot.
- State: `data/narrativa/volume_scanner_state.json` (scan count, rolling history, and a
  `narrative_discoveries` field shared with `narrative_monitor.py`'s auto-discovery).

### `narrative_monitor.py`
- **Clusters**: a curated CSV dictionary (`mint,label,symbol`) groups tokens into
  narratives (AI agents, dogs, PolitiFi, DePIN, gaming, RWA, ...). Not shipped in this
  repo — supply your own.
- **`scan`**: heat per cluster (`vol1h × 24 / vol24h` acceleration proxy, or a real 7-day
  baseline once the loop has accumulated ≥6 readings spanning ≥24h) + quality-filtered
  candidates inside the hottest cluster.
- **`risk <mint>`**: pulls 14 days of buy/sell flow for one mint from Dune
  (`dex_solana.trades`), z-scores today's net outflow against the trailing baseline, and
  reports the validated crash-probability context (see `docs/methodology.md`) plus
  intraday buy/sell pressure from gmgn.
- **`loop`**: zero-Dune 24/7 heat loop; on a "hot" cluster, additionally searches
  DexScreener for brand-new tokens matching that narrative and logs them for
  `volume_scanner.py`'s state file to pick up.
- Also exposed as a library — `filter_optimizer.py` and `telegram_bot.py` both
  `import narrative_monitor as nm` to reuse `dex_tokens`, `quality`, `gmgn`,
  `dune_flow_14d`, and `netflow_z` (DRY).

### `crash_monitor.py`
- Pulls 8 independent market indicators, each mapped to a 0–100 sub-score via a hand-tuned
  step function, then combines them with fixed weights into a single **Risk Score**:

  | Indicator | Weight |
  |---|---|
  | Fear & Greed Index | 0.20 |
  | BTC 7-day return | 0.15 |
  | SOL 7-day return | 0.15 |
  | BTC funding rate | 0.15 |
  | SOL funding rate | 0.10 |
  | BTC dominance shift (vs. rolling 24h baseline) | 0.10 |
  | BTC open-interest change (vs. rolling 24h baseline) | 0.10 |
  | Total market cap 24h change | 0.05 |

  Weights are renormalized over whatever subset of indicators is available that scan (an
  API failure doesn't null the whole score — it falls back to the last successful reading
  for that field and reweights the rest).
- Score bands: `<30` LOW, `<50` MODERATE, `<65` ELEVATED, `<80` HIGH, `≥80` EXTREME.
  Telegram alert fires at ≥50.
- State: `data/narrativa/crash_monitor_state.json` (rolling 200-entry history + daily
  dominance/OI baselines).

### `filter_optimizer.py`
Composes 3 independent gates on a single mint — explicitly framed by backtestability,
not lumped into one score:

1. **NOT-A-RUG** (current snapshot via gmgn, *not backtestable historically* — sensible
   defaults, not "optimized" ones): renounced mint+freeze, not honeypot, top-10 < 30%
   (informational only above 50k holders — that's CEX/LP custody, not dev concentration),
   sell tax < 10%.
2. **EXIT-IS-EXECUTABLE** (current snapshot): liquidity ≥ $15k and 24h volume ≥ $50k.
3. **NO ACTIVE CRASH SIGNAL** (validated, out-of-sample — see `docs/methodology.md`):
   `net_outflow_z < 2.5`. Falls back to a free, unvalidated sell/buy-ratio proxy via gmgn
   when Dune has no venue coverage for the pair.

### `telegram_bot.py`
Pure I/O glue: long-polls `getUpdates`, extracts a base58 Solana mint from the message text
with a regex, shells out to `filter_optimizer.py <mint>` as a subprocess, and relays stdout
back to the chat (truncated to Telegram's 4096-char limit). No logic of its own beyond
that — every constraint (read-only, gate reasons, disclaimer) is inherited from
`filter_optimizer.py`'s own output.

## State & persistence

No database. Each script keeps a small JSON file under `data/narrativa/` (created on first
run via `Path.mkdir(parents=True, exist_ok=True)` — the directory does not need to exist
beforehand):

| File | Written by | Contents |
|---|---|---|
| `volume_scanner_state.json` | `volume_scanner.py`, `narrative_monitor.py` (shared field) | scan/candidate/alert counters, rolling history, narrative auto-discoveries |
| `loop_state.json` | `narrative_monitor.py loop` | 8-day rolling heat snapshots per cluster (for the 7d baseline) |
| `crash_monitor_state.json` | `crash_monitor.py` | scan/alert counters, 200-entry score history, daily dominance/OI baselines |

## External dependencies

- **Python 3.10+**, stdlib only for the monitors (`urllib`, `json`, `subprocess`, `pathlib`)
- **`gmgn-cli`** (npm package) — installed globally, invoked as a subprocess; used strictly
  for read-only `token info` / `token security` queries
- **Dune Analytics API key** — only for `narrative_monitor.py risk` and
  `filter_optimizer.py`, one small single-mint query per call
- **Telegram Bot API** — optional push for the monitors, required for `telegram_bot.py`
