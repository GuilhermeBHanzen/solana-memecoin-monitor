"""crash_monitor.py — monitor READ-ONLY de risco de crash do mercado crypto.

NAO preve o futuro. Mede o RISCO ATUAL do mercado com base em dados objetivos
(Fear&Greed, BTC/SOL 7d, funding rates, OI, dominancia, mcap total) e calcula
um Risk Score composto (0-100). Alerta via Telegram quando ultrapassa thresholds.
A decisao do que fazer com a informacao e do Guilherme.

Rode a cada 1h: `python crash_monitor.py --loop`.
Fontes: alternative.me (Fear&Greed), CoinGecko (global/precos), Binance futures
(funding/OI) — todas gratis, sem API key. NUNCA usa GMGN_PRIVATE_KEY/gmgn-swap.
"""
import sys, os, json, time, urllib.request, urllib.error, pathlib, datetime as dt, argparse

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = pathlib.Path(__file__).resolve().parent.parent
STATE = ROOT / "data/narrativa/crash_monitor_state.json"

DEFAULT_INTERVAL = 3600  # 1h
API_SLEEP = 0.5

WEIGHTS = {
    "fear_greed":    0.20,
    "btc_7d":        0.15,
    "sol_7d":        0.15,
    "btc_funding":   0.15,
    "sol_funding":   0.10,
    "btc_dominance": 0.10,
    "oi_change":     0.10,
    "mcap_24h":      0.05,
}

DISCLAIMER = "[crash_monitor — read-only, mede risco atual, nao preve futuro. A decisao e sua.]"


def env(name):
    p = ROOT / ".env"
    if not p.exists():
        return None
    for line in p.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s.startswith(name + "=") and "=" in s:
            return s.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def http_get_json(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "crash-monitor"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.status, json.load(resp)


# ---------------- coleta ----------------

def fetch_fear_greed():
    try:
        _, data = http_get_json("https://api.alternative.me/fng/?limit=7&format=json")
        vals = data.get("data") or []
        if not vals:
            return None
        return int(vals[0]["value"])
    except Exception as e:
        print(f"  [fear&greed err] {e}", flush=True)
        return None


def fetch_coingecko_global():
    try:
        _, data = http_get_json("https://api.coingecko.com/api/v3/global")
        d = data.get("data") or {}
        return {
            "total_mcap_usd": (d.get("total_market_cap") or {}).get("usd"),
            "mcap_24h_change": d.get("market_cap_change_percentage_24h_usd"),
            "btc_dominance": (d.get("market_cap_percentage") or {}).get("btc"),
        }
    except urllib.error.HTTPError as e:
        if e.code == 429:
            print("  [coingecko global] 429 rate limit — usando dados do ultimo scan", flush=True)
        else:
            print(f"  [coingecko global err] {e}", flush=True)
        return None
    except Exception as e:
        print(f"  [coingecko global err] {e}", flush=True)
        return None


def fetch_coingecko_prices():
    # /simple/price nao suporta 7d change (so 24h) apesar do briefing citar
    # include_7d_change; /coins/markets com price_change_percentage=7d retorna
    # ambos numa unica call, dentro do orcamento de max 2 calls/scan.
    try:
        url = ("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd"
               "&ids=bitcoin,solana,ethereum&price_change_percentage=24h,7d")
        _, data = http_get_json(url)
        out = {}
        for row in data:
            out[row["id"]] = {
                "usd": row.get("current_price"),
                "usd_24h_change": row.get("price_change_percentage_24h_in_currency"),
                "usd_7d_change": row.get("price_change_percentage_7d_in_currency"),
            }
        return out
    except urllib.error.HTTPError as e:
        if e.code == 429:
            print("  [coingecko prices] 429 rate limit — usando dados do ultimo scan", flush=True)
        else:
            print(f"  [coingecko prices err] {e}", flush=True)
        return None
    except Exception as e:
        print(f"  [coingecko prices err] {e}", flush=True)
        return None


def fetch_funding_rate(symbol):
    try:
        url = f"https://fapi.binance.com/fapi/v1/fundingRate?symbol={symbol}&limit=3"
        _, data = http_get_json(url)
        if not data:
            return None
        return float(data[-1]["fundingRate"])
    except Exception as e:
        print(f"  [funding {symbol} err] {e}", flush=True)
        return None


def fetch_open_interest(symbol):
    try:
        url = f"https://fapi.binance.com/fapi/v1/openInterest?symbol={symbol}"
        _, data = http_get_json(url)
        return float(data["openInterest"])
    except Exception as e:
        print(f"  [open interest {symbol} err] {e}", flush=True)
        return None


# ---------------- scoring ----------------

def score_fear_greed(fg):
    if fg is None:
        return None
    if fg >= 80:
        return 90
    if fg >= 65:
        return 60
    if fg >= 45:
        return 35
    if fg >= 25:
        return 25
    return 40


def score_btc_7d(btc_7d):
    if btc_7d is None:
        return None
    if btc_7d <= -20:
        return 100
    if btc_7d <= -10:
        return 80
    if btc_7d <= -5:
        return 55
    if btc_7d <= -2:
        return 35
    if btc_7d >= 15:
        return 50
    if btc_7d >= 10:
        return 40
    return 20


def score_sol_7d(sol_7d):
    if sol_7d is None:
        return None
    if sol_7d <= -25:
        return 100
    if sol_7d <= -15:
        return 85
    if sol_7d <= -8:
        return 60
    if sol_7d <= -3:
        return 35
    if sol_7d >= 20:
        return 55
    if sol_7d >= 12:
        return 40
    return 20


def score_funding(funding):
    if funding is None:
        return None
    if funding >= 0.001:
        return 95
    if funding >= 0.0005:
        return 70
    if funding >= 0.0002:
        return 50
    if funding >= 0.0001:
        return 35
    if funding >= -0.0001:
        return 25
    if funding >= -0.0003:
        return 20
    return 15


def score_btc_dominance(dom_change):
    if dom_change is None:
        return None
    if dom_change >= 5:
        return 85
    if dom_change >= 3:
        return 65
    if dom_change >= 1:
        return 45
    if dom_change >= -1:
        return 30
    if dom_change >= -3:
        return 40
    return 55


def score_oi_change(oi_change_pct, btc_7d):
    if oi_change_pct is None:
        return None
    if oi_change_pct >= 20 and (btc_7d is not None and btc_7d < 0):
        return 90
    if oi_change_pct >= 15:
        return 65
    if oi_change_pct >= 5:
        return 40
    if oi_change_pct >= -5:
        return 25
    return 30


def score_mcap_24h(mcap_change):
    if mcap_change is None:
        return None
    if mcap_change <= -10:
        return 90
    if mcap_change <= -5:
        return 65
    if mcap_change <= -2:
        return 40
    if mcap_change <= 0:
        return 30
    return 20


def risk_level(score):
    if score < 30:
        return "LOW", "🟢", "Market healthy. Conditions favorable for risk-on."
    if score < 50:
        return "MODERATE", "🟡", "Some caution signals. Monitor closely."
    if score < 65:
        return "ELEVATED", "🟠", "Multiple risk factors. Consider tightening stops."
    if score < 80:
        return "HIGH", "🔴", "Significant crash risk. Reduce exposure. Protect capital."
    return "EXTREME", "🔴🔴", "Capital preservation mode. Cash/stables recommended."


# ---------------- state ----------------

def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {"last_scan": None, "scans": 0, "alerts_sent": 0, "history": [], "baselines": {}}


def save_state(st):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, indent=2), encoding="utf-8")


def maybe_update_baselines(st, btc_dominance, btc_oi, now_iso):
    baselines = st.get("baselines") or {}
    set_at = baselines.get("set_at")
    need_new = not baselines or not set_at
    if not need_new:
        try:
            last = dt.datetime.fromisoformat(set_at)
            need_new = (dt.datetime.now() - last) >= dt.timedelta(days=1)
        except Exception:
            need_new = True
    if need_new and btc_dominance is not None and btc_oi is not None:
        st["baselines"] = {"btc_dominance": btc_dominance, "btc_oi": btc_oi, "set_at": now_iso}
    return st


# ---------------- telegram ----------------

def tg_send(text):
    tok, chat = env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID") or env("TELEGRAM_USER_ID")
    if not tok or not chat:
        return False
    body = json.dumps({"chat_id": chat, "text": text}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendMessage",
                                 data=body, headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=20)
        return True
    except Exception as e:
        print(f"  [telegram err] {e}", flush=True)
        return False


# ---------------- scan ----------------

def run_scan(st):
    now = dt.datetime.now()
    now_iso = now.isoformat(timespec="seconds")
    ts = time.time()

    print(f"=== crash_monitor scan {now.strftime('%Y-%m-%d %H:%M:%S')} ===", flush=True)

    fg = fetch_fear_greed()
    time.sleep(API_SLEEP)
    glob = fetch_coingecko_global()
    time.sleep(API_SLEEP)
    prices = fetch_coingecko_prices()
    time.sleep(API_SLEEP)
    btc_funding = fetch_funding_rate("BTCUSDT")
    time.sleep(API_SLEEP)
    sol_funding = fetch_funding_rate("SOLUSDT")
    time.sleep(API_SLEEP)
    btc_oi = fetch_open_interest("BTCUSDT")

    last_hist = (st.get("history") or [])[-1] if st.get("history") else {}

    if glob is None:
        print("  usando global/dominance/mcap do ultimo scan (fallback)", flush=True)
        total_mcap_usd = (last_hist.get("total_mcap_t") or 0) * 1e12 or None
        mcap_24h_change = last_hist.get("mcap_24h")
        btc_dominance = last_hist.get("btc_dominance")
    else:
        total_mcap_usd = glob.get("total_mcap_usd")
        mcap_24h_change = glob.get("mcap_24h_change")
        btc_dominance = glob.get("btc_dominance")

    if prices is None:
        print("  usando precos do ultimo scan (fallback)", flush=True)
        btc_price = last_hist.get("btc_price")
        sol_price = last_hist.get("sol_price")
        btc_7d = last_hist.get("btc_7d")
        sol_7d = last_hist.get("sol_7d")
    else:
        btc_price = (prices.get("bitcoin") or {}).get("usd")
        sol_price = (prices.get("solana") or {}).get("usd")
        btc_7d = (prices.get("bitcoin") or {}).get("usd_7d_change")
        sol_7d = (prices.get("solana") or {}).get("usd_7d_change")

    st = maybe_update_baselines(st, btc_dominance, btc_oi, now_iso)
    baselines = st.get("baselines") or {}
    base_dom = baselines.get("btc_dominance")
    base_oi = baselines.get("btc_oi")

    dom_change = (btc_dominance - base_dom) if (btc_dominance is not None and base_dom is not None) else None
    oi_change_pct = (((btc_oi - base_oi) / base_oi) * 100) if (btc_oi is not None and base_oi) else None

    s_fg = score_fear_greed(fg)
    s_btc7 = score_btc_7d(btc_7d)
    s_sol7 = score_sol_7d(sol_7d)
    s_btcf = score_funding(btc_funding)
    s_solf = score_funding(sol_funding)
    s_dom = score_btc_dominance(dom_change)
    s_oi = score_oi_change(oi_change_pct, btc_7d)
    s_mcap = score_mcap_24h(mcap_24h_change)

    scored = {
        "fear_greed": s_fg, "btc_7d": s_btc7, "sol_7d": s_sol7,
        "btc_funding": s_btcf, "sol_funding": s_solf, "btc_dominance": s_dom,
        "oi_change": s_oi, "mcap_24h": s_mcap,
    }
    avail = {k: v for k, v in scored.items() if v is not None}
    if not avail:
        print("  ERRO: nenhum indicador disponivel — abortando scan", flush=True)
        return st, None
    wsum = sum(WEIGHTS[k] for k in avail)
    risk_score = sum(v * WEIGHTS[k] for k, v in avail.items()) / wsum

    level, emoji, desc = risk_level(risk_score)

    def fg_label(v):
        if v is None:
            return "n/a"
        if v <= 25: return "Extreme Fear"
        if v <= 45: return "Fear"
        if v <= 55: return "Neutral"
        if v <= 75: return "Greed"
        return "Extreme Greed"

    def fmt(x, suf="", nd=2):
        return f"{x:.{nd}f}{suf}" if x is not None else "n/a"

    print("\n📊 Indicators:")
    print(f"  Fear&Greed: {fg if fg is not None else 'n/a'} ({fg_label(fg)}) -> risk {s_fg if s_fg is not None else 'n/a'}")
    print(f"  BTC 7d: {fmt(btc_7d, '%')} -> risk {s_btc7 if s_btc7 is not None else 'n/a'}")
    print(f"  SOL 7d: {fmt(sol_7d, '%')} -> risk {s_sol7 if s_sol7 is not None else 'n/a'}")
    print(f"  BTC Funding: {fmt(btc_funding, '', 6)} -> risk {s_btcf if s_btcf is not None else 'n/a'}")
    print(f"  SOL Funding: {fmt(sol_funding, '', 6)} -> risk {s_solf if s_solf is not None else 'n/a'}")
    dom_txt = f"{dom_change:+.2f}pp ({btc_dominance:.1f}%)" if dom_change is not None else "n/a"
    print(f"  BTC Dom: {dom_txt} -> risk {s_dom if s_dom is not None else 'n/a'}")
    oi_txt = f"{oi_change_pct:+.1f}%" if oi_change_pct is not None else "n/a"
    print(f"  OI Delta: {oi_txt} -> risk {s_oi if s_oi is not None else 'n/a'}")
    print(f"  MCap 24h: {fmt(mcap_24h_change, '%')} -> risk {s_mcap if s_mcap is not None else 'n/a'}")

    total_mcap_t = (total_mcap_usd / 1e12) if total_mcap_usd else None
    print("\n📈 Context:")
    print(f"  BTC: ${btc_price:,.0f} ({fmt(btc_7d, '%')} 7d)" if btc_price else "  BTC: n/a")
    print(f"  SOL: ${sol_price:,.2f} ({fmt(sol_7d, '%')} 7d)" if sol_price else "  SOL: n/a")
    print(f"  Total MCap: ${total_mcap_t:.2f}T" if total_mcap_t else "  Total MCap: n/a")
    print(f"  BTC Dom: {btc_dominance:.1f}% ({dom_change:+.2f}pp)" if (btc_dominance is not None and dom_change is not None) else f"  BTC Dom: {fmt(btc_dominance, '%')}")

    print(f"\n{emoji} RISK SCORE: {risk_score:.0f}/100 — {level}")
    print(f"  {desc}")
    print(DISCLAIMER)

    hist_entry = {
        "ts": ts, "risk_score": round(risk_score, 1), "fear_greed": fg,
        "btc_price": btc_price, "sol_price": sol_price,
        "btc_7d": btc_7d, "sol_7d": sol_7d,
        "btc_funding": btc_funding, "sol_funding": sol_funding,
        "btc_dominance": btc_dominance, "btc_oi": btc_oi,
        "total_mcap_t": total_mcap_t, "mcap_24h": mcap_24h_change,
        "risk_level": level,
    }
    st["last_scan"] = now_iso
    st["scans"] = st.get("scans", 0) + 1
    st["history"] = (st.get("history") or [])[-199:] + [hist_entry]

    alert_sent = False
    if risk_score >= 50:
        tag = "🔴🔴 EXTREME" if risk_score >= 80 else ("🔴 HIGH RISK" if risk_score >= 65 else "⚠️ RISK ELEVATED")
        lines = [f"{tag}: {risk_score:.0f}/100 ({now.strftime('%Y-%m-%d %H:%M')})", ""]
        lines.append("📊 Indicators:")
        lines.append(f"  Fear&Greed: {fg if fg is not None else 'n/a'} ({fg_label(fg)}) -> risk {s_fg if s_fg is not None else 'n/a'}")
        lines.append(f"  BTC 7d: {fmt(btc_7d, '%')} -> risk {s_btc7 if s_btc7 is not None else 'n/a'}")
        lines.append(f"  SOL 7d: {fmt(sol_7d, '%')} -> risk {s_sol7 if s_sol7 is not None else 'n/a'}")
        lines.append(f"  BTC Funding: {fmt(btc_funding, '', 6)} -> risk {s_btcf if s_btcf is not None else 'n/a'}")
        lines.append(f"  SOL Funding: {fmt(sol_funding, '', 6)} -> risk {s_solf if s_solf is not None else 'n/a'}")
        lines.append(f"  BTC Dom: {dom_txt} -> risk {s_dom if s_dom is not None else 'n/a'}")
        lines.append(f"  OI Delta: {oi_txt} -> risk {s_oi if s_oi is not None else 'n/a'}")
        lines.append(f"  MCap 24h: {fmt(mcap_24h_change, '%')} -> risk {s_mcap if s_mcap is not None else 'n/a'}")
        lines.append("")
        lines.append("📈 Context:")
        if btc_price: lines.append(f"  BTC: ${btc_price:,.0f} ({fmt(btc_7d, '%')} 7d)")
        if sol_price: lines.append(f"  SOL: ${sol_price:,.2f} ({fmt(sol_7d, '%')} 7d)")
        if total_mcap_t: lines.append(f"  Total MCap: ${total_mcap_t:.2f}T")
        if btc_dominance is not None: lines.append(f"  BTC Dom: {btc_dominance:.1f}% ({dom_change:+.2f}pp)" if dom_change is not None else f"  BTC Dom: {btc_dominance:.1f}%")
        lines.append("")
        lines.append(f"{emoji} {desc}")
        lines.append("")
        lines.append(DISCLAIMER)
        msg = "\n".join(lines)
        if tg_send(msg):
            alert_sent = True
            st["alerts_sent"] = st.get("alerts_sent", 0) + 1
            print("\n  [telegram] alerta enviado", flush=True)
        else:
            print("\n  [telegram] nao configurado (TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID ou TELEGRAM_USER_ID no .env)", flush=True)

    save_state(st)
    return st, hist_entry


def cmd_history(st):
    hist = (st.get("history") or [])[-10:]
    if not hist:
        print("sem historico ainda.")
        return
    print(f"{'ts':<20}{'risk':>6}  {'level':<10}{'F&G':>5}{'BTC7d':>8}{'SOL7d':>8}")
    for h in hist:
        ts_s = dt.datetime.fromtimestamp(h["ts"]).strftime("%Y-%m-%d %H:%M")
        print(f"{ts_s:<20}{h.get('risk_score', 0):>6.0f}  {h.get('risk_level', 'n/a'):<10}"
              f"{h.get('fear_greed', 'n/a')!s:>5}{h.get('btc_7d', 0) or 0:>8.1f}{h.get('sol_7d', 0) or 0:>8.1f}")


def main():
    ap = argparse.ArgumentParser(description="crash_monitor — risco de crash do mercado crypto (read-only)")
    ap.add_argument("--loop", action="store_true", help="loop continuo")
    ap.add_argument("--interval", type=int, default=DEFAULT_INTERVAL, help="intervalo do loop em segundos")
    ap.add_argument("--history", action="store_true", help="mostra ultimos 10 readings do state")
    args = ap.parse_args()

    st = load_state()

    if args.history:
        cmd_history(st)
        return

    if args.loop:
        print(f"=== crash_monitor loop (intervalo {args.interval}s) === ctrl+c para parar", flush=True)
        while True:
            st, _ = run_scan(st)
            time.sleep(args.interval)
    else:
        run_scan(st)


if __name__ == "__main__":
    main()
