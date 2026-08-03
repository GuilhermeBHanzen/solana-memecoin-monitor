# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [1.0.0] - 2026-08-03

### Added

- `volume_scanner.py` — read-only discovery of sub-6h-old Solana tokens gaining momentum,
  via DexScreener boosts/profiles with a gmgn-cli quality check on hits.
- `narrative_monitor.py` — narrative-cluster heat tracking, per-mint crash-risk context
  (`net_outflow_z`), and a zero-Dune 24/7 heat loop with narrative auto-discovery.
- `crash_monitor.py` — composite market-wide Risk Score (0–100) from 8 weighted indicators
  (Fear & Greed, BTC/SOL momentum, funding rates, open interest, dominance, market cap).
- `filter_optimizer.py` — 3-gate defensive screen per mint (not-a-rug, exit-is-executable,
  no active crash signal).
- `telegram_bot.py` — long-poll Telegram bot exposing `filter_optimizer.py` to chat.
- Initial documentation: architecture, methodology (with the underlying statistical
  validation — 144K+ mint entry-signal test, 979-mint exit-signal generalization), and CLI
  reference.
