"""volume_scanner.py — scanner READ-ONLY de tokens Solana com momentum nascente.

NAO e bot. NAO emite ordens. NAO diz "compre X". Detecta tokens RECEM-CRIADOS
(<6h) que estao ganhando volume/traction ANTES de aparecerem nos "top trending",
via DexScreener boosted tokens + latest profiles (gratis, sem API key).

Diferenca do narrative_monitor.py: aquele so conhece os 34 tokens fixos do
dicionario de narrativa. Este descobre tokens NOVOS via DexScreener discovery
endpoints (boosts/profiles), fora do dicionario.

Fontes: DexScreener (gratis) p/ descoberta + dados de par.
  gmgn-cli (read-only) so no quality check dos poucos candidatos com momentum.
  Telegram (opcional) so alerta, via .env.
NUNCA usa GMGN_PRIVATE_KEY/gmgn-swap/gmgn-cooking. Segredos so em .env.
"""
import sys, os, json, time, subprocess, shutil, urllib.request, urllib.error, pathlib, datetime as dt

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = pathlib.Path(__file__).resolve().parent.parent
STATE = ROOT / "data/narrativa/volume_scanner_state.json"

DEX_BOOSTS_URL = "https://api.dexscreener.com/token-boosts/top/v1"
DEX_PROFILES_URL = "https://api.dexscreener.com/token-profiles/latest/v1"
DEX_TOKENS_URL = "https://api.dexscreener.com/latest/dex/tokens/{mint}"
DEX_SLEEP_S = 0.3

# --- filtros de candidato (gratis, DexScreener) ---
MAX_AGE_MIN = 360          # 6 horas
MIN_LIQ_USD = 5_000
MIN_VOL1H_USD = 1_000
MOMENTUM_TH = 1.5          # vol1h > 1.5x de vol6h/6

# --- quality check (gmgn-cli, read-only, so p/ candidatos com momentum) ---
MIN_HOLDERS = 30
MAX_TOP10 = 0.40

LOOP_INTERVAL = 300        # 5 minutos

DISCLAIMER = ("\n[read-only] Sem ordens, sem auto buy/sell, sem chave de execucao. "
              "Isto NAO e 'call' de compra — sao candidatos/contexto. A decisao e o risco sao SEUS.")


def env(name):
    path = ROOT / ".env"
    if not path.exists():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s.startswith(name + "=") and "=" in s:
            return s.split("=", 1)[1].strip().strip('"').strip("'")
    return None


# ---------------- DexScreener (gratis) ----------------
def _dex_get(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "volume-scanner"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as e:
        print(f"  [dexscreener err] {url} -> {e}", flush=True)
        return None
    finally:
        time.sleep(DEX_SLEEP_S)


def discover_candidates():
    """boosted tokens + latest profiles, filtrado chainId=solana, deduplicado por mint."""
    mints = {}  # mint -> hint dict (o que vier do discovery, pra referencia)

    boosts = _dex_get(DEX_BOOSTS_URL) or []
    if isinstance(boosts, dict):
        boosts = boosts.get("tokens") or boosts.get("data") or []
    for t in boosts:
        if t.get("chainId") != "solana":
            continue
        mint = t.get("tokenAddress")
        if mint:
            mints.setdefault(mint, {"src": []})["src"].append("boost")

    profiles = _dex_get(DEX_PROFILES_URL) or []
    if isinstance(profiles, dict):
        profiles = profiles.get("tokens") or profiles.get("data") or []
    for t in profiles:
        if t.get("chainId") != "solana":
            continue
        mint = t.get("tokenAddress")
        if mint:
            mints.setdefault(mint, {"src": []})["src"].append("profile")

    return mints


def dex_pair_data(mint):
    """dados do par de maior liquidez p/ um mint: price, liq, vol1h/6h/24h, age_min, mcap, symbol."""
    data = _dex_get(DEX_TOKENS_URL.format(mint=mint))
    if not data:
        return None
    pairs = data.get("pairs") if isinstance(data, dict) else data
    pairs = [p for p in (pairs or []) if p]
    if not pairs:
        return None
    best = max(pairs, key=lambda p: (p.get("liquidity") or {}).get("usd") or 0)
    vol = best.get("volume") or {}
    created = best.get("pairCreatedAt")
    age_min = (time.time() * 1000 - created) / 60000 if created else None
    return {
        "symbol": (best.get("baseToken") or {}).get("symbol", ""),
        "name": (best.get("baseToken") or {}).get("name", ""),
        "price": float(best.get("priceUsd") or 0) or None,
        "liq": (best.get("liquidity") or {}).get("usd") or 0,
        "vol1h": vol.get("h1") or 0,
        "vol6h": vol.get("h6") or 0,
        "vol24h": vol.get("h24") or 0,
        "age_min": age_min,
        "mcap": best.get("marketCap") or best.get("fdv"),
    }


def classify_mcap(mcap):
    if not mcap:
        return "?"
    if mcap < 50_000:
        return "MICRO"
    if mcap <= 500_000:
        return "SMALL"
    return "MID"


# ---------------- gmgn-cli (read-only) ----------------
GMGN_BIN = shutil.which("gmgn-cli") or shutil.which("gmgn-cli.cmd") or "gmgn-cli"


def gmgn(cmd, mint):
    win = sys.platform == "win32"
    argv = f'"{GMGN_BIN}" token {cmd} --chain sol --address {mint} --raw' if win else \
           [GMGN_BIN, "token", cmd, "--chain", "sol", "--address", mint, "--raw"]
    try:
        r = subprocess.run(argv, shell=win, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=40)
        out = (r.stdout or "").strip()
        i = out.find("{")
        return json.loads(out[i:]) if i >= 0 else None
    except Exception:
        return None


def quality_check(mint):
    """holders/top10/renounced/honeypot via gmgn. n/a se gmgn-cli indisponivel."""
    info = gmgn("info", mint)
    sec = gmgn("security", mint)
    q = {"holders": None, "top10": None, "renounced": None, "honeypot": None, "src": bool(info or sec)}
    if info:
        q["holders"] = info.get("holder_count")
    if sec:
        try:
            q["top10"] = float(sec.get("top_10_holder_rate")) if sec.get("top_10_holder_rate") is not None else None
        except (TypeError, ValueError):
            pass
        q["renounced"] = bool(sec.get("renounced_mint")) and bool(sec.get("renounced_freeze_account"))
        q["honeypot"] = bool(sec.get("is_honeypot") or sec.get("honeypot"))
    return q


def passes_quality(q):
    if not q["src"]:
        return False, "gmgn n/a"
    reasons = []
    if q["holders"] is None or q["holders"] <= MIN_HOLDERS:
        reasons.append("holders")
    if q["top10"] is None or q["top10"] >= MAX_TOP10:
        reasons.append("top10")
    if q["honeypot"]:
        reasons.append("honeypot")
    if q["renounced"] is False:
        reasons.append("nao-renounced")
    return (not reasons), ",".join(reasons)


# ---------------- Telegram (opcional) ----------------
def tg_send(text):
    tok = os.getenv("TELEGRAM_BOT_TOKEN") or env("TELEGRAM_BOT_TOKEN")
    chat = os.getenv("TELEGRAM_CHAT_ID") or env("TELEGRAM_CHAT_ID") or env("TELEGRAM_USER_ID")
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


# ---------------- state (snapshot p/ tendencia entre scans) ----------------
def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {"last_scan": None, "scans": 0, "candidates_found": 0, "alerts_sent": 0, "history": []}


def save_state(st):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, indent=2), encoding="utf-8")


def format_alert(mint, d, q, momentum):
    age = d.get("age_min") or 0
    holders = q["holders"] if q["holders"] is not None else "n/a"
    top10 = f"{q['top10']:.0%}" if q["top10"] is not None else "n/a"
    name = d.get("name") or d.get("symbol") or mint[:6]
    sym = d.get("symbol") or mint[:6]
    return (
        f"🔍 EARLY: {name} (${sym})\n"
        f"   age={age:.0f}min | mcap=${(d.get('mcap') or 0):,.0f} | vol1h=${d.get('vol1h', 0):,.0f} | momentum={momentum:.1f}×\n"
        f"   liq=${d.get('liq', 0):,.0f} | holders={holders} | top10={top10}\n"
        f"   mint: {mint}\n"
        f"{DISCLAIMER}"
    )


# ============================ SCAN ============================
def run_scan():
    now = dt.datetime.now()
    print(f"=== volume_scanner @ {now.strftime('%Y-%m-%d %H:%M:%S')} ===", flush=True)

    discovered = discover_candidates()
    print(f"discovery: {len(discovered)} mints unicos (boosts + latest profiles, solana)", flush=True)

    st = load_state()
    st["scans"] = st.get("scans", 0) + 1

    candidates = []
    for mint in discovered:
        d = dex_pair_data(mint)
        if not d:
            continue
        age = d.get("age_min")
        if age is None or age >= MAX_AGE_MIN:
            continue
        if (d.get("liq") or 0) <= MIN_LIQ_USD:
            continue
        if (d.get("vol1h") or 0) <= MIN_VOL1H_USD:
            continue
        vol6h = d.get("vol6h") or 0
        momentum = (d.get("vol1h") / (vol6h / 6)) if vol6h > 0 else None
        d["momentum"] = momentum
        d["mcap_class"] = classify_mcap(d.get("mcap"))
        candidates.append((mint, d))

    st["candidates_found"] = st.get("candidates_found", 0) + len(candidates)

    print(f"\ncandidatos apos filtro (age<{MAX_AGE_MIN}min, liq>${MIN_LIQ_USD:,}, vol1h>${MIN_VOL1H_USD:,}): {len(candidates)}")
    if candidates:
        print(f"{'symbol':<12}{'class':<7}{'age_min':>9}{'mcap_$':>13}{'liq_$':>11}{'vol1h_$':>11}{'momentum':>10}")
        for mint, d in sorted(candidates, key=lambda x: x[1].get("momentum") or 0, reverse=True):
            mom = d.get("momentum")
            mom_s = f"{mom:.2f}x" if mom is not None else "n/a"
            print(f"{(d.get('symbol') or mint[:6]):<12}{d['mcap_class']:<7}{(d.get('age_min') or 0):>9.0f}"
                  f"{(d.get('mcap') or 0):>13,.0f}{d.get('liq', 0):>11,.0f}{d.get('vol1h', 0):>11,.0f}{mom_s:>10}")

    ts = time.time()
    for mint, d in candidates:
        st.setdefault("history", []).append({
            "ts": ts, "mint": mint, "symbol": d.get("symbol"),
            "vol1h": d.get("vol1h"), "momentum": d.get("momentum"), "mcap": d.get("mcap"),
        })
    st["history"] = st.get("history", [])[-500:]

    hot = [(m, d) for m, d in candidates if (d.get("momentum") or 0) > MOMENTUM_TH]
    print(f"\ncom momentum > {MOMENTUM_TH}x: {len(hot)}")

    alerts_sent = 0
    if hot:
        for mint, d in hot:
            print(f"  [quality check] {d.get('symbol') or mint[:6]} ({mint})...", flush=True)
            q = quality_check(mint)
            ok, reasons = passes_quality(q)
            if not ok:
                print(f"    fail: {reasons}", flush=True)
                continue
            msg = format_alert(mint, d, q, d["momentum"])
            print("\n" + msg, flush=True)
            sent = tg_send(msg)
            print(f"    [telegram] {'enviado' if sent else 'nao configurado (TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID no .env)'}", flush=True)
            alerts_sent += 1
    else:
        print("  nenhum candidato com momentum suficiente — sem alerta (log silencioso).", flush=True)

    st["alerts_sent"] = st.get("alerts_sent", 0) + alerts_sent
    st["last_scan"] = now.isoformat(timespec="seconds")
    save_state(st)

    print(f"\n--- resumo: scans={st['scans']} candidatos_total={st['candidates_found']} alertas_total={st['alerts_sent']} ---")
    print(DISCLAIMER)


def cmd_loop(interval=LOOP_INTERVAL):
    print(f"=== loop volume_scanner (intervalo {interval}s) === ctrl+c para parar", flush=True)
    while True:
        try:
            run_scan()
        except Exception as e:
            print(f"[erro no scan] {e}", flush=True)
        time.sleep(interval)


def main():
    args = sys.argv[1:]
    if "--loop" in args:
        interval = LOOP_INTERVAL
        if "--interval" in args:
            interval = int(args[args.index("--interval") + 1])
        cmd_loop(interval)
    else:
        run_scan()


if __name__ == "__main__":
    main()
