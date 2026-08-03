"""filter_optimizer.py — screen DEFENSIVO por mint (READ-ONLY, operacao MANUAL).
Aplica o combo defensivo e imprime PASSA/NAO-PASSA por gate + porque. NAO diz "compre X";
diz "passa/nao-passa nos filtros de DEFESA". Decisao e risco sao do usuario.

3 gates (honestidade sobre backtest):
  1. NAO-RUG        (snapshot ATUAL via gmgn; NAO backtestavel historicamente -> defaults
                     sensatos, nao "otimizados"): renounced mint+freeze, nao-honeypot,
                     top10<30%, sell_tax baixo.
  2. SAIDA-EXECUTAVEL (snapshot atual via DexScreener): liq>=$15k + vol24h coerente.
  3. CRASH ATIVO    (sinal VALIDADO + OOS, PASSO 2): net_outflow_z<Z_EXIT (sem surto).
                     Z_EXIT=2.5 escolhido por validacao OOS (lift +10.4pp, holds out-of-sample).

Reusa narrative_monitor (DRY). Dune so on-demand p/ o z. NUNCA GMGN_PRIVATE_KEY/swap/cooking.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import narrative_monitor as nm

Z_EXIT = 2.5          # threshold do sinal de saida validado OOS (PASSO 2 z-sweep)
MIN_LIQ = 15_000
MIN_VOL24 = 50_000
MAX_TOP10 = 0.30
BLUECHIP_HOLDERS = 50_000   # acima disso, top10 = custodia CEX/LP, nao dump de dev
MAX_SELL_TAX = 0.10
PROXY_SB_1H = 2.0     # fallback venue-gap: sell/buy 1h acima disso = surto (proxy, SEM z OOS)
PROXY_SB_24H = 1.5    # idem 24h

def proxy_surge(mint):
    """Fallback GRATIS qdo Dune nao cobre o par (venue gap): razao sell/buy via gmgn info.
    Proxy grosseiro, SEM validacao OOS — NAO substitui o z; so roda quando o z e impossivel."""
    pr = (nm.gmgn("info", mint) or {}).get("price") or {}
    def f(x):
        try: return float(x)
        except (TypeError, ValueError): return None
    b1, s1 = f(pr.get("buy_volume_1h")), f(pr.get("sell_volume_1h"))
    b24, s24 = f(pr.get("buy_volume_24h")), f(pr.get("sell_volume_24h"))
    r1 = (s1/b1) if (b1 and s1 is not None and b1 > 0) else None
    r24 = (s24/b24) if (b24 and s24 is not None and b24 > 0) else None
    if r1 is None and r24 is None:
        return None
    surge = (r1 is not None and r1 > PROXY_SB_1H) or (r24 is not None and r24 > PROXY_SB_24H)
    return {"r1": r1, "r24": r24, "surge": surge}

def screen(mint):
    dx = nm.dex_tokens([mint]).get(mint, {})
    sym = dx.get("symbol") or mint[:6]
    q = nm.quality(mint)
    print(f"=== filter_optimizer: {sym} ({mint}) ===")

    # gate 1 — NAO-RUG (estado atual, NAO backtestado)
    g1, r1 = True, []
    if q["honeypot"]: g1 = False; r1.append("HONEYPOT")
    if q["renounced"] is False: g1 = False; r1.append("nao-renounced(mint/freeze)")
    # top10: em token com muitos holders (>50k) a concentracao e custodia de CEX/LP,
    # nao dump de dev -> informativo, nao hard-fail. Em token fresco/pequeno = risco real.
    bluechip = q["holders"] is not None and q["holders"] > BLUECHIP_HOLDERS
    if q["top10"] is not None and q["top10"] > MAX_TOP10:
        if bluechip: r1.append(f"top10={q['top10']:.0%} (info: {q['holders']:,} holders=CEX/LP, nao hard-fail)")
        else: g1 = False; r1.append(f"top10={q['top10']:.0%}>30%")
    if q["sell_tax"] is not None and q["sell_tax"] > MAX_SELL_TAX: g1 = False; r1.append(f"sell_tax={q['sell_tax']:.0%}")
    if not q["src"]: r1.append("gmgn n/a")
    print(f"  [1] NAO-RUG (snapshot atual, nao-backtestado): {'PASSA' if g1 else 'FALHA'}"
          + (f"  ({', '.join(r1)})" if r1 else ""))

    # gate 2 — SAIDA-EXECUTAVEL (estado atual)
    liq = dx.get("liq") or 0; vol24 = dx.get("vol24") or 0
    g2, r2 = True, []
    if liq < MIN_LIQ: g2 = False; r2.append(f"liq=${liq:,.0f}<$15k")
    if vol24 < MIN_VOL24: g2 = False; r2.append(f"vol24h=${vol24:,.0f}<$50k")
    print(f"  [2] SAIDA-EXECUTAVEL (liq/vol atuais): {'PASSA' if g2 else 'FALHA'}"
          + (f"  ({', '.join(r2)})" if r2 else f"  (liq=${liq:,.0f}, vol24h=${vol24:,.0f})"))

    # gate 3 — CRASH ATIVO (z validado OOS via Dune; fallback = proxy gmgn se venue gap)
    print("  [3] CRASH ATIVO (net_outflow_z 14d via Dune)... ", end="", flush=True)
    series = nm.dune_flow_14d(mint)
    z, nh = nm.netflow_z(series) if series else (None, None)
    g3_proxy = False
    if z is not None:
        g3 = z < Z_EXIT
        print(f"z={z:+.2f} (thr {Z_EXIT}) -> {'sem surto (PASSA)' if g3 else 'SURTO DE VENDA ATIVO (FALHA)'}")
    else:
        px = proxy_surge(mint)
        if px is None:
            g3 = None
            print("z indisponivel (venue gap/historico curto) e proxy gmgn sem dados")
        else:
            g3_proxy = True
            g3 = not px["surge"]
            r1 = f"{px['r1']:.2f}" if px["r1"] is not None else "n/a"
            r24 = f"{px['r24']:.2f}" if px["r24"] is not None else "n/a"
            tag = ("⚠️ surto de venda (proxy, sem z calibrado) (FALHA)" if px["surge"]
                   else "sem surto (PASSA via proxy, sem z calibrado)")
            print(f"z indisponivel -> PROXY gmgn sell/buy 1h={r1} 24h={r24} "
                  f"(thr {PROXY_SB_1H}/{PROXY_SB_24H}) -> {tag}")

    # veredito defensivo
    if g3 is False or g1 is False or g2 is False:
        verd = "NAO-PASSA nos filtros de defesa" + \
               ((" — SURTO DE VENDA ATIVO" + (" (proxy)" if g3_proxy else "")) if g3 is False else "")
    elif g3 is None:
        verd = "PARCIAL — gates 1/2 ok mas sinal de crash indisponivel (decida com cautela)"
    else:
        verd = ("PASSA nos filtros de defesa" +
                (" [gate 3 via proxy, sem z calibrado]" if g3_proxy else "") +
                " (NAO e call de compra — VOCE decide com SL/TP proprios)")
    print(f"  => {verd}")
    print(nm.DISCLAIMER)

def main():
    if len(sys.argv) < 2:
        print("uso: filter_optimizer.py <MINT>"); return
    screen(sys.argv[1])

if __name__ == "__main__":
    main()
