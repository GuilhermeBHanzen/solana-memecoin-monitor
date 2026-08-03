# Methodology

This document is the statistical backing for the thresholds used in `crash_monitor.py`,
`narrative_monitor.py risk`, and `filter_optimizer.py`. Every claim below was tested on
real Solana DEX data before it was hard-coded into a script.

## Design goals

Most "signals" in memecoin trading are asserted, not tested. The goal here was to avoid
the two most common ways this kind of analysis lies to itself:

- **Survivorship bias** — if you build your dataset from tokens that "made it," every
  feature looks predictive, because "made it" is downstream of nearly everything.
- **Look-ahead bias** — if the label leaks information from after the decision point,
  backtest performance is fiction.

Both were eliminated by construction: the panel is **every token alive at time *t***
(not tokens selected in hindsight for having pumped), and the label is **always the
forward return from *t* to *t+h***, walk-forward, never in-sample.

## Data

- Source: Dune Analytics, `dex_solana.trades`
- Universe: all Solana tokens reaching **≥$1M/day** volume at least once
- Window: 19 months, 2025-01-27 → 2026-07-21
- Scale: 203,028 token-days, **144,290 unique mints**
- Cost: ~350 Dune credits for the full cross-sectional pull

## Base rate: what the universe actually looks like

Before testing any signal, the raw survival statistics of the universe were computed
directly (no model, just counting):

- **97.6%** of mints appear in exactly one weekly snapshot (median lifetime = 1 week)
- **93.6%** of tokens that reach ≥$1M/day volume are dead within the following week

This is the denominator every other result below has to be read against. It's also the
number `crash_monitor.py`'s docstring cites directly as the structural base rate, and the
reason `filter_optimizer.py` treats "passes the gates" as **risk reduction**, never as
"safe to buy."

## TEST 1 — Entry signal (buy timing) → **NO-GO**

**Question:** does any observable state at time *t* predict positive forward return,
net of fees?

**Design:** rank every token alive at *t* by 8 candidate features — `age`, `log(volume)`,
`log(number of trades)`, realized volatility, volume acceleration, 1-period and 4-period
momentum, net order-flow. Compute the cross-sectional Spearman information coefficient
(IC) between each feature and forward return, per weekly snapshot, over 78 weeks; report
mean IC with 95% CI and t-stat, plus top-decile-vs-equal-weight spread, **after a 6%
round-trip fee**. Horizons: 1, 2, and 4 weeks. Death (forward return absent because the
token stopped trading) is scored as a full loss, not dropped — dropping it would silently
reintroduce survivorship bias.

**Result:**

| Feature | Mean IC | t-stat | Interpretation |
|---|---|---|---|
| `age` | +0.63 | +87 | Highest IC of any feature — but see below |
| `log(volume)` | +0.29 | +21 | |
| `log(trades)` | +0.22 | +23 | |
| `volatility` | −0.17 | −6 | |
| `volume accel.` | +0.15 | +10 | |
| `momentum (4-period)` | +0.06 | +2.6 | |
| `net-flow` | −0.02 | −1.5 | Statistically indistinguishable from zero |
| `momentum (1-period)` | +0.005 | +0.2 | Statistically indistinguishable from zero |

The top feature, `age`, is a **survivorship artifact**: IC(age → binary survival) = +0.636,
essentially identical to IC(age → forward return) = +0.631. It isn't predicting return —
it's predicting "hasn't died yet," which is nearly the same thing in a market this lethal.

Even the top decile of the strongest feature, post-fee, returned **−51%/week**. Running the
same design with deaths *dropped* instead of scored as losses flips every IC's sign and
sends the baseline return to +1057% — the textbook signature of survivorship bias, kept
here deliberately as a sanity check that the no-drop design was doing its job.

**Conclusion:** no cross-sectional entry feature survives fees. Lowering the volume floor
only made outcomes worse (more death, not less). This is why `volume_scanner.py` and
`narrative_monitor.py` are explicitly framed as *candidate discovery*, never a buy signal —
the research doesn't support one.

## TEST 2 — Exit/defense signal → **real, validated, generalizes out-of-sample**

**Question:** does an abnormal sell-flow surge on day *t* predict worse-than-baseline
forward drawdown? Baseline here is **intra-token** (each token's own unconditional forward
return distribution), specifically to avoid the survivorship trap in TEST 1 — this is not
a cross-token comparison.

**Two candidate signals were tested:**

- **Signal A** — `sell_share > 0.60` (majority of a day's volume is sells)
- **Signal B** — `net_outflow_z > 2.0` (net USD outflow z-scored against the token's own
  trailing 14-day baseline)

### Phase 1 — 33 hand-curated tokens (full lifetime history)

| Signal | h=1d | h=3d | h=7d |
|---|---|---|---|
| A (sell_share) | dif −0.4%, not significant beyond h=1 | fades | ~inert |
| B (net_outflow_z) | dif **−2.4%**, P(drop>20%) 3.2% vs 1.1% | dif **−2.2%**, 12.6% vs 5.7% | dif **−3.1%**, 24.4% vs 16.2% |

Signal B looked real; Signal A didn't. The obvious next question: is Signal B an artifact
of curating only 33 tokens?

### Phase 2 — Generalization on 979 independently-selected tokens

Validation set: every token with ≥7 distinct days ≥$1M/day, excluding majors/stables/LST/
wrapped assets — **979 mints (965 with usable data)**, buy/sell with no volume floor, 12
months of data, 235,094 token-days. Same design, same 33-curated methodology, plus a
**placebo control**: the same test re-run on randomly shuffled days from the same tokens,
which should show *no* effect if the original result were spurious.

| Horizon | Median forward return, surge vs. baseline | 95% CI | Placebo null band (95%) | P(drawdown>20%) surge vs. baseline | Tokens negative |
|---|---|---|---|---|---|
| 1 day | **−2.8%** | [−3.0%, −2.4%] | ±0.1% (real effect 25× outside null) | 8.0% vs 2.4% (3.3×) | 699/801 (87%) |
| 3 days | **−2.7%** | [−3.2%, −2.2%] | ±0.2% (real effect ~13× outside null) | 17.7% vs 9.9% (1.8×) | 617/794 (78%) |
| 7 days | **−3.4%** | [−4.3%, −2.5%] | ±0.4% (real effect ~10× outside null) | 31.5% vs 23.9% | 574/789 (73%) |

**All three verdict checks pass:**
1. The median difference is statistically significant (CI excludes 0) at every horizon.
2. The placebo control confirms it isn't noise — the real effect sits 10–25× outside the
   null band produced by randomly shuffled days.
3. The direction is consistent per-token, not just in aggregate (73–87% of tokens show a
   negative median difference).

Magnitude is nearly identical between the curated set and the 979-token generalization
(h=3d: −2.2% curated vs. −2.7% generalized) — this was not an artifact of the original 33.
Signal A (`sell_share`) was re-tested on the same 979-token sample and again showed no
predictive value (lift ≈ 0) — dropped for good.

**Honest scope of the signal:** it's defined for tokens with ≥7 days ≥$1M (i.e. enough
history to compute a 14-day z-score baseline) — it does **not** cover the 97.6% of mints
that are one-day wonders and die before there's a baseline to compute. It's strongest at
h=1–3 days; incremental value shrinks by h=7 (by then the token was often already heading
down for other reasons). Daily granularity is a lower bound — a real-time flow signal
would likely be stronger, but that wasn't tested here.

**Conclusion: Signal B (`net_outflow_z`) generalizes.** It is the basis for:

- The `Z_WARN`/`Z_HOT`/`Z_CRIT` thresholds (2.0 / 2.5 / 3.0) in `narrative_monitor.py risk`
- The `net_outflow_z < 2.5` crash gate in `filter_optimizer.py` (`Z_EXIT`, chosen via a
  separate out-of-sample threshold sweep over the same validated signal — see
  `Z_EXIT` in `filter_optimizer.py`'s docstring)
- Part of the composite Risk Score philosophy in `crash_monitor.py` (market-wide version of
  the same "detect abnormal flow, don't predict direction" logic)

It is framed everywhere it's used as **risk reduction, not alpha** — the same honest
framing the data supports.

## What this means for the tools in this repo

| Tool | What the research says it can and can't do |
|---|---|
| `volume_scanner.py` | Surfaces early-momentum candidates. **No entry timing edge was found** — this is discovery, not a buy signal. |
| `narrative_monitor.py scan` | Same — narrative heat + quality filters surface candidates, not calls. |
| `narrative_monitor.py risk` | Uses the **validated** exit signal to warn of active sell-flow surges. Absence of a warning is not a buy signal — it's absence of one specific risk. |
| `crash_monitor.py` | Market-wide version of "detect abnormal conditions," not a market-direction predictor. |
| `filter_optimizer.py` | Gate 1 and 2 are current-state sanity checks (not backtested — deliberately not oversold as such). Gate 3 is the one gate backed by out-of-sample validation. |
