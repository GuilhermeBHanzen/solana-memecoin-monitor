"""narrative_monitor.py — monitor READ-ONLY de narrativa + swing (operacao MANUAL).

NAO e bot. NAO emite ordens. NAO diz "compre X". Da 3 coisas pro usuario DECIDIR:
  scan            -> (1) narrativas quentes AGORA + (2) tokens que passam filtros de
                     qualidade DENTRO do cluster quente (candidatos p/ VOCE avaliar).
  risk <MINT>     -> (3) alerta defensivo de crash (net_outflow_z de 14d, sinal VALIDADO)
                     + (4) contexto de swing (idade/mcap/vol/liq + pressao intraday).

Fontes (custo): DexScreener = GRATIS sem key (heat/price/liq/age/mcap).
  gmgn-cli = read-only (holders/seguranca), so nos membros do cluster quente.
  Dune query 8045992 = SO on-demand no `risk` (14d de 1 mint, execucao pequena).
NUNCA usa GMGN_PRIVATE_KEY/gmgn-swap/gmgn-cooking. Segredos so em .env.

O EDGE real e a DISCIPLINA DE SAIDA do usuario (SL/TP/time-stop), nao o monitor
"acertar" a compra. A compra nao tem edge provado (TEST 1 = NO-GO). O unico sinal
verificado e DEFENSIVO (TEST 2, generalizado em 979 tokens): ver data/narrativa/RUMO_XSEC.md.
"""
import sys, os, json, csv, time, subprocess, shutil, urllib.request, urllib.error, urllib.parse, pathlib, datetime as dt
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = pathlib.Path(__file__).resolve().parent.parent
DICT = ROOT / "data/narrativa/dicionario_v1_membros.csv"
QID = 8045992

# --- filtros de qualidade (candidatos, NAO calls) ---
MIN_LIQ = 15_000
MIN_HOLDERS = 80
MAX_TOP10 = 0.30
MIN_AGE_MIN = 5
HEAT_ACCEL_TH = 2.0     # v1: proxy intraday (vol_1h*24 / vol_24h). 7d-baseline real = loop (PASSO 3)
# --- constantes VALIDADAS do TEST 2 (net_outflow_z), p/ contexto do alerta ---
Z_WARN, Z_HOT, Z_CRIT = 2.0, 2.5, 3.0
PDROP = {1: (0.080, 0.024), 3: (0.177, 0.099), 7: (0.315, 0.239)}  # P(queda>20%): surto vs baseline
MORTALITY_WK = 0.936    # 93,6%/semana a >=$1M/dia (TEST 1)
# --- loop 24/7 (ZERO Dune): baseline 7d REAL acumulado em loop_state.json ---
STATE = ROOT / "data/narrativa/loop_state.json"
VS_STATE = ROOT / "data/narrativa/volume_scanner_state.json"  # discoveries: campo compartilhado c/ volume_scanner.py
LOOP_INTERVAL = 900      # 15min
BASELINE_MULT = 2.0      # narrativa quente = vol24h do cluster > 2x media 7d
WARMING_MULT = 1.3       # alerta de "esquentando" — log console so, sem Telegram
MIN_BASE_READINGS = 6    # baseline so confiavel com >=6 leituras cobrindo >=24h; antes disso usa accel

# --- auto-discovery de tokens novos em clusters HOT (DexScreener search, gratis) ---
NARRATIVE_SEARCH = {
    "AI-agents 2024": "AI agent solana",
    "dogs": "dog solana meme",
    "cats 2024": "cat solana meme",
    "PolitiFi": "trump solana meme politics",
    "depin": "depin solana",
    "gaming": "gaming solana crypto",
    "RWA": "RWA solana tokenized",
}
DISCOVERY_MAX_AGE_MIN = 1440   # 24h
DISCOVERY_MIN_VOL = 10_000

def env(name):
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s.startswith(name + "=") and "=" in s:
            return s.split("=", 1)[1].strip().strip('"').strip("'")
    return None

def load_clusters():
    cl = {}
    for r in csv.DictReader(open(DICT, encoding="utf-8")):
        cl.setdefault(r["label"], []).append({"mint": r["mint"], "symbol": r.get("symbol", "")})
    return cl

# ---------------- DexScreener (gratis) ----------------
def dex_tokens(mints):
    """retorna {mint: {price,liq,vol24,vol6,vol1,age_min,mcap,symbol}} (par de maior liq)."""
    out = {}
    for i in range(0, len(mints), 30):
        batch = ",".join(mints[i:i+30])
        url = f"https://api.dexscreener.com/latest/dex/tokens/{batch}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "narrative-monitor"})
            data = json.load(urllib.request.urlopen(req, timeout=20))
        except Exception as e:
            print(f"  [dexscreener err] {e}", flush=True); continue
        by = {}
        for p in (data.get("pairs") or []):
            m = (p.get("baseToken") or {}).get("address")
            if not m: continue
            by.setdefault(m, []).append(p)
        for m, ps in by.items():
            best = max(ps, key=lambda z: (z.get("liquidity") or {}).get("usd") or 0)
            vol = lambda k: sum((q.get("volume") or {}).get(k) or 0 for q in ps)
            created = best.get("pairCreatedAt")
            age_min = (time.time()*1000 - created)/60000 if created else None
            out[m] = {
                "symbol": (best.get("baseToken") or {}).get("symbol", ""),
                "price": float(best.get("priceUsd") or 0) or None,
                "liq": (best.get("liquidity") or {}).get("usd") or 0,
                "vol24": vol("h24"), "vol6": vol("h6"), "vol1": vol("h1"),
                "age_min": age_min,
                "mcap": best.get("marketCap") or best.get("fdv"),
            }
        time.sleep(0.3)
    return out

def dex_search_narrative(query, known_mints=None):
    """Search DexScreener for tokens matching a narrative query.
    Returns list of {mint, symbol, age_min, mcap, vol, liq} for Solana results
    (age<24h, vol24h>$10k) que ainda NAO estao no dicionario (known_mints)."""
    known_mints = known_mints or set()
    url = f"https://api.dexscreener.com/latest/dex/search?q={urllib.parse.quote(query)}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "narrative-monitor"})
        data = json.load(urllib.request.urlopen(req, timeout=20))
    except Exception as e:
        print(f"  [dexscreener search err] {e}", flush=True)
        return []
    finally:
        time.sleep(0.3)
    out, seen = [], set()
    for p in (data.get("pairs") or []):
        if p.get("chainId") != "solana":
            continue
        base = p.get("baseToken") or {}
        mint = base.get("address")
        if not mint or mint in known_mints or mint in seen:
            continue
        created = p.get("pairCreatedAt")
        age_min = (time.time()*1000 - created)/60000 if created else None
        if age_min is None or age_min >= DISCOVERY_MAX_AGE_MIN:
            continue
        vol24 = (p.get("volume") or {}).get("h24") or 0
        if vol24 <= DISCOVERY_MIN_VOL:
            continue
        seen.add(mint)
        out.append({
            "mint": mint, "symbol": base.get("symbol", ""),
            "age_min": age_min, "mcap": p.get("marketCap") or p.get("fdv"),
            "vol": vol24, "liq": (p.get("liquidity") or {}).get("usd") or 0,
        })
    return out

# ---------------- gmgn-cli (read-only) ----------------
GMGN_BIN = shutil.which("gmgn-cli") or shutil.which("gmgn-cli.cmd") or "gmgn-cli"

def gmgn(cmd, mint):
    # Windows: gmgn-cli e shim .cmd -> precisa shell=True (senao FileNotFoundError silencioso)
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

def quality(mint):
    """filtros de qualidade via gmgn. Retorna dict de metricas + PASS/motivos. n/a se indisponivel."""
    info = gmgn("info", mint); sec = gmgn("security", mint)
    q = {"holders": None, "top10": None, "renounced": None, "honeypot": None,
         "buy_tax": None, "sell_tax": None, "src": bool(info or sec)}
    if info:
        q["holders"] = info.get("holder_count")
    if sec:
        try: q["top10"] = float(sec.get("top_10_holder_rate")) if sec.get("top_10_holder_rate") is not None else None
        except (TypeError, ValueError): pass
        q["renounced"] = bool(sec.get("renounced_mint")) and bool(sec.get("renounced_freeze_account"))
        q["honeypot"] = bool(sec.get("is_honeypot") or sec.get("honeypot"))
        try:
            q["buy_tax"] = float(sec.get("buy_tax") or 0); q["sell_tax"] = float(sec.get("sell_tax") or 0)
        except (TypeError, ValueError): pass
    return q

# ---------------- Dune on-demand: 14d buy/sell de 1 mint ----------------
def dune_flow_14d(mint, lookback=21):
    key = env("DUNE_API_KEY")
    H = {"X-DUNE-API-KEY": key}
    def call(url, method="GET", body=None):
        data = json.dumps(body).encode() if body is not None else None
        h = dict(H)
        if body is not None: h["Content-Type"] = "application/json"
        r = urllib.request.Request(url, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(r, timeout=90) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
    sql = f"""
WITH base AS (
  SELECT block_time, amount_usd,
    CASE WHEN token_bought_mint_address = '{mint}' THEN 'buy' ELSE 'sell' END AS side
  FROM dex_solana.trades
  WHERE (token_bought_mint_address = '{mint}' OR token_sold_mint_address = '{mint}')
    AND block_time >= now() - interval '{lookback}' day AND amount_usd IS NOT NULL
)
SELECT CAST(date_trunc('day', block_time) AS date) AS d,
       sum(amount_usd) FILTER (WHERE side='buy') AS buy_vol,
       sum(amount_usd) FILTER (WHERE side='sell') AS sell_vol
FROM base GROUP BY 1 ORDER BY 1
"""
    call(f"https://api.dune.com/api/v1/query/{QID}", "PATCH", {"query_sql": sql})
    st, txt = call(f"https://api.dune.com/api/v1/query/{QID}/execute", "POST", {})
    eid = json.loads(txt).get("execution_id") if txt.strip().startswith("{") else None
    if not eid: return None
    state = None
    for _ in range(30):
        st, txt = call(f"https://api.dune.com/api/v1/execution/{eid}/status")
        j = json.loads(txt); state = j.get("state")
        if state in ("QUERY_STATE_COMPLETED", "QUERY_STATE_FAILED", "QUERY_STATE_CANCELLED"): break
        time.sleep(4)
    if state != "QUERY_STATE_COMPLETED": return None
    st, txt = call(f"https://api.dune.com/api/v1/execution/{eid}/results?limit=1000")
    rows = json.loads(txt).get("result", {}).get("rows", [])
    series = []
    for r in rows:
        b = r.get("buy_vol") or 0.0; s = r.get("sell_vol") or 0.0
        series.append({"d": r["d"], "net": (s - b)})
    return series

def netflow_z(series):
    if not series or len(series) < 9: return None, None
    nets = [x["net"] for x in series]
    hist = nets[:-1][-14:]              # ate 14 dias anteriores
    if len(hist) < 8: return None, None
    mu = sum(hist)/len(hist)
    sd = (sum((x-mu)**2 for x in hist)/len(hist)) ** 0.5
    if sd == 0: return None, None
    return (nets[-1]-mu)/sd, len(hist)

# ============================ COMANDOS ============================
DISCLAIMER = ("\n[read-only] Sem ordens, sem auto buy/sell, sem chave de execucao. "
              "Isto NAO e 'call' de compra — sao candidatos/contexto/risco. A decisao e o risco sao SEUS.")

def heat_snapshot(clusters):
    """heat por cluster via DexScreener (gratis). Retorna (heat, dx);
    heat = [(label, vol24, accel, n_membros)] ordenado por vol24 desc."""
    all_mints = [m["mint"] for ms in clusters.values() for m in ms]
    dx = dex_tokens(all_mints)
    heat = []
    for label, ms in clusters.items():
        mints = [m["mint"] for m in ms]
        v24 = sum(dx.get(m, {}).get("vol24") or 0 for m in mints)
        v1 = sum(dx.get(m, {}).get("vol1") or 0 for m in mints)
        accel = (v1*24)/v24 if v24 > 0 else 0
        heat.append((label, v24, accel, len(mints)))
    heat.sort(key=lambda x: x[1], reverse=True)
    return heat, dx

def cmd_scan(only_cluster=None):
    clusters = load_clusters()
    heat, dx = heat_snapshot(clusters)
    print("=== (1) HEAT DE NARRATIVA (agora) ===")
    print("proxy v1 = accel intraday (vol_1h x24 / vol_24h); baseline 7d real acumula no `loop`")
    print(f"{'cluster':<16}{'vol24h_$':>14}{'accel':>8}{'membros':>9}  flag")
    for label, v24, accel, n in heat:
        flag = "HOT" if accel >= HEAT_ACCEL_TH and v24 > 0 else ""
        print(f"{label:<16}{v24:>14,.0f}{accel:>8.2f}{n:>9}  {flag}")

    hot = [h for h in heat if h[2] >= HEAT_ACCEL_TH and h[1] > 0]
    target = only_cluster or (hot[0][0] if hot else heat[0][0])
    print(f"\n=== (2) CANDIDATOS FILTRADOS no cluster '{target}' (NAO sao calls) ===")
    print(f"filtros: liq>${MIN_LIQ:,} | holders>{MIN_HOLDERS} | top10<{MAX_TOP10:.0%} | "
          f"age>{MIN_AGE_MIN}min | renounced+nao-honeypot")
    print(f"{'symbol':<10}{'liq_$':>11}{'holders':>9}{'top10':>7}{'age_min':>9}{'mcap_$':>13}  status")
    members = clusters.get(target, [])
    for m in members:
        mint = m["mint"]; d = dx.get(mint, {})
        q = quality(mint)
        liq = d.get("liq") or 0; age = d.get("age_min"); mcap = d.get("mcap")
        reasons = []
        if liq < MIN_LIQ: reasons.append("liq")
        if q["holders"] is not None and q["holders"] < MIN_HOLDERS: reasons.append("holders")
        if q["top10"] is not None and q["top10"] > MAX_TOP10: reasons.append("top10")
        if age is not None and age < MIN_AGE_MIN: reasons.append("age")
        if q["honeypot"]: reasons.append("HONEYPOT")
        if q["renounced"] is False: reasons.append("nao-renounced")
        na = "" if q["src"] else " (gmgn n/a)"
        status = ("PASS" if not reasons else "fail:" + ",".join(reasons)) + na
        hol = q["holders"] if q["holders"] is not None else "n/a"
        t10 = f"{q['top10']:.0%}" if q["top10"] is not None else "n/a"
        agem = f"{age:.0f}" if age is not None else "n/a"
        mc = f"{mcap:,.0f}" if mcap else "n/a"
        print(f"{(d.get('symbol') or m.get('symbol') or mint[:6]):<10}{liq:>11,.0f}{str(hol):>9}{t10:>7}{agem:>9}{mc:>13}  {status}")
    print(DISCLAIMER)

def cmd_risk(mint):
    dx = dex_tokens([mint]).get(mint, {})
    sym = dx.get("symbol") or mint[:6]
    print(f"=== risk {sym} ({mint}) ===")
    print("(3) ALERTA DEFENSIVO — net_outflow_z 14d (sinal VALIDADO, TEST 2). Puxando Dune...", flush=True)
    series = dune_flow_14d(mint)
    z, nh = netflow_z(series) if series else (None, None)
    if z is None:
        print("  z indisponivel (historico <9 dias ou sem dados Dune)")
    else:
        lvl = "CRIT" if z >= Z_CRIT else "HOT" if z >= Z_HOT else "WARN" if z >= Z_WARN else "ok"
        print(f"  net_outflow_z = {z:+.2f}  ({nh}d base)  -> {lvl}")
        if z >= Z_WARN:
            print(f"  contexto (validado, 979 tokens): surto z>2 => P(queda>20%): "
                  f"h1 {PDROP[1][0]:.0%} vs base {PDROP[1][1]:.0%} | "
                  f"h3 {PDROP[3][0]:.0%} vs {PDROP[3][1]:.0%} | h7 {PDROP[7][0]:.0%} vs {PDROP[7][1]:.0%}")
        else:
            print("  sem surto anormal de venda AGORA (nao e sinal de compra — so ausencia de alerta)")
    mcap0 = dx.get("mcap") or 0
    if mcap0 and mcap0 >= 50_000_000:
        print(f"  base-rate: {MORTALITY_WK:.0%}/semana dos memecoins >=$1M/dia morrem (TEST 1); "
              f"mcap alto (${mcap0:,.0f}) reduz — mas nao elimina — esse risco estrutural.")
    else:
        print(f"  base-rate: {MORTALITY_WK:.0%}/semana dos tokens >=$1M/dia morrem (TEST 1). Risco estrutural ALTO.")

    info = gmgn("info", mint); pr = (info or {}).get("price") or {}
    def fnum(x):
        try: return float(x)
        except (TypeError, ValueError): return None
    b1, s1 = fnum(pr.get("buy_volume_1h")), fnum(pr.get("sell_volume_1h"))
    print("\n(4) CONTEXTO SWING:")
    age_h = (dx.get("age_min") or 0)/60
    if dx.get("mcap"):
        print(f"  idade ~{age_h:.1f}h | mcap ${dx.get('mcap'):,.0f} | vol24h ${dx.get('vol24') or 0:,.0f} | liq ${dx.get('liq') or 0:,.0f}")
    else:
        print(f"  idade ~{age_h:.1f}h | vol24h ${dx.get('vol24') or 0:,.0f} | liq ${dx.get('liq') or 0:,.0f}")
    if b1 is not None and s1 is not None and (b1+s1) > 0:
        print(f"  pressao intraday 1h (gmgn, contexto): buy ${b1:,.0f} / sell ${s1:,.0f} "
              f"(sell_share {s1/(b1+s1):.0%})")
    crash = z is not None and z >= Z_WARN
    thin = (dx.get("liq") or 0) < MIN_LIQ
    if crash:
        verdict = "EVITA/SAI — surto de venda ativo + risco de crash elevado"
    elif thin:
        verdict = "CUIDADO — liquidez fina, saida com slippage"
    else:
        verdict = "sem alerta ativo — VOCE decide entrada/saida com SL/TP proprios"
    print(f"  resumo: {verdict}")
    print(DISCLAIMER)

# ---------------- loop 24/7 + alerta Telegram opcional (ZERO Dune) ----------------
def tg_send(text):
    """push Telegram OPCIONAL (so alerta, read-only). Precisa TELEGRAM_BOT_TOKEN +
    TELEGRAM_CHAT_ID no .env — sem eles, so console (nao e erro)."""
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
        print(f"  [telegram err] {e}")
        return False

def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {"snaps": []}

def log_narrative_discoveries(ts, discoveries_by_label):
    """grava descobertas de auto-discovery (clusters HOT) no state do
    volume_scanner.py (mesmo arquivo, campo 'narrative_discoveries') — nao
    mexe nos outros campos (scans/history/etc) escritos por aquele script."""
    try:
        st = json.loads(VS_STATE.read_text(encoding="utf-8"))
    except Exception:
        st = {}
    nd = st.get("narrative_discoveries", [])
    for label, found in discoveries_by_label.items():
        for d in found:
            nd.append({"ts": ts, "label": label, **d})
    st["narrative_discoveries"] = nd[-500:]
    VS_STATE.parent.mkdir(parents=True, exist_ok=True)
    VS_STATE.write_text(json.dumps(st, indent=2), encoding="utf-8")

def cmd_loop(interval=LOOP_INTERVAL, once=False):
    """scan de heat a cada `interval`s. Quente = vol24h do cluster > BASELINE_MULT x
    media 7d (baseline REAL em loop_state.json). Enquanto baseline nao tem
    >=MIN_BASE_READINGS leituras cobrindo >=24h, cai no accel intraday.
    Entre WARMING_MULT e BASELINE_MULT = so log console (nao spamma Telegram).
    Em cluster HOT, busca auto-discovery de tokens novos via DexScreener search.
    ZERO Dune aqui — so DexScreener (gratis)."""
    print(f"=== loop narrativa (intervalo {interval}s, ZERO Dune) === ctrl+c para parar", flush=True)
    while True:
        ts = time.time()
        now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
        clusters = load_clusters()
        known_mints = {m["mint"] for ms in clusters.values() for m in ms}
        heat, _ = heat_snapshot(clusters)
        st = load_state()
        hots, warmings = [], []
        for label, v24, accel, n in heat:
            if v24 <= 0:
                continue
            hist = [s for s in st["snaps"] if s["label"] == label and ts - s["ts"] <= 7*86400]
            span = (max(s["ts"] for s in hist) - min(s["ts"] for s in hist)) if hist else 0
            if len(hist) >= MIN_BASE_READINGS and span >= 86400:
                base = sum(s["v24"] for s in hist)/len(hist)
                ratio = (v24/base) if base > 0 else 0
                desc = f"vol24h ${v24:,.0f} = {ratio:.1f}x media 7d (${base:,.0f})"
            else:
                ratio = accel
                desc = f"accel intraday {accel:.1f}x (baseline 7d ainda acumulando)"
            if ratio >= BASELINE_MULT:
                hots.append((label, ratio, desc))
            elif ratio >= WARMING_MULT:
                warmings.append((label, ratio, desc))

        for label, ratio, desc in warmings:
            print(f"⚠️  WARMING {label}: accel {ratio:.1f}× ({desc}, monitorando...)", flush=True)

        alert_lines = []
        discoveries_by_label = {}
        for label, ratio, desc in hots:
            line = f"🔥 HOT {label}: {desc}"
            query = NARRATIVE_SEARCH.get(label)
            if query:
                found = dex_search_narrative(query, known_mints)
                if found:
                    discoveries_by_label[label] = found
                    disc_txt = ", ".join(
                        f"{d['symbol'] or d['mint'][:6]} (age={d['age_min']:.0f}min, ${(d['mcap'] or 0):,.0f} mcap)"
                        for d in found
                    )
                    line += f"\n   + new tokens in this narrative: {disc_txt}"
            alert_lines.append(line)

        new_snaps = [s for s in st["snaps"] if ts - s["ts"] <= 8*86400] + \
                    [{"ts": ts, "label": label, "v24": v24} for label, v24, _, _ in heat]
        STATE.write_text(json.dumps({"snaps": new_snaps}), encoding="utf-8")

        if discoveries_by_label:
            log_narrative_discoveries(ts, discoveries_by_label)

        if alert_lines:
            msg = (f"[narrativa {now}]\n" + "\n".join(alert_lines) +
                   "\n(read-only — NAO e call de compra; rode filter_optimizer.py no mint antes de decidir)")
            print(msg, flush=True)
            print(f"  [telegram] {'enviado' if tg_send(msg) else 'nao configurado (TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID no .env)'}",
                  flush=True)
        else:
            top = ", ".join(f"{h[0]} {h[2]:.1f}x" for h in heat[:3])
            print(f"[{now}] sem narrativa quente (top accel: {top})", flush=True)
        if once:
            break
        time.sleep(interval)

def main():
    args = sys.argv[1:]
    if not args or args[0] not in ("scan", "risk", "loop"):
        print("uso: narrative_monitor.py scan [--cluster LABEL]\n"
              "     narrative_monitor.py risk <MINT>\n"
              "     narrative_monitor.py loop [--interval SEG] [--once]")
        return
    if args[0] == "loop":
        itv = int(args[args.index("--interval")+1]) if "--interval" in args else LOOP_INTERVAL
        cmd_loop(itv, once="--once" in args)
        return
    if args[0] == "scan":
        only = None
        if "--cluster" in args:
            only = args[args.index("--cluster")+1]
        cmd_scan(only)
    else:
        if len(args) < 2:
            print("uso: narrative_monitor.py risk <MINT>"); return
        cmd_risk(args[1])

if __name__ == "__main__":
    main()
