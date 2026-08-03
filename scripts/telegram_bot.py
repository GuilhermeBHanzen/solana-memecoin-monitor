"""telegram_bot.py — bot READ-ONLY de consulta (operacao MANUAL).

Recebe um mint SOL via mensagem Telegram -> roda filter_optimizer.py (subprocess)
-> devolve o screen defensivo (passa/nao-passa por gate + porque). NUNCA emite
"compre X" — a saida do filter_optimizer ja termina com o DISCLAIMER read-only.

Push de narrativa quente NAO e daqui: vem do `narrative_monitor.py loop` (tg_send).
Este script so responde consultas (long-poll getUpdates; urllib puro, zero deps).

Segredos so em .env: TELEGRAM_BOT_TOKEN (obrigatorio), TELEGRAM_CHAT_ID (so p/ push
do loop). Sem GMGN_PRIVATE_KEY, sem swap/cooking, sem auto buy/sell.
Custo por consulta: gate 3 = 1 execucao pequena Dune (14d de 1 mint) — informado
ao usuario na resposta; venue gap cai no proxy gmgn (gratis).
"""
import sys, json, re, time, subprocess, pathlib, urllib.request
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import narrative_monitor as nm

MINT_RE = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")   # base58 SOL
PY = sys.executable
FO = str(pathlib.Path(__file__).parent / "filter_optimizer.py")
TG_MAX = 4000            # limite de mensagem Telegram (4096) com folga

def api(method, body=None, timeout=60):
    tok = nm.env("TELEGRAM_BOT_TOKEN")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/{method}",
                                 data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)

def main():
    if not nm.env("TELEGRAM_BOT_TOKEN"):
        print("TELEGRAM_BOT_TOKEN ausente no .env — cria o bot no @BotFather e adiciona a linha. "
              "NAO rodo sem (nao invento credencial).")
        return
    print("bot read-only ouvindo (long-poll). Manda um mint SOL -> devolvo screen defensivo. ctrl+c para parar.")
    offset = None
    while True:
        try:
            upd = api("getUpdates", {"timeout": 50, **({"offset": offset} if offset else {})}, timeout=70)
        except Exception as e:
            print(f"[getUpdates err] {e} — retry 10s")
            time.sleep(10)
            continue
        for u in upd.get("result", []):
            offset = u["update_id"] + 1
            msg = u.get("message") or {}
            chat = (msg.get("chat") or {}).get("id")
            txt = msg.get("text") or ""
            if not chat:
                continue
            m = MINT_RE.search(txt)
            if not m:
                api("sendMessage", {"chat_id": chat, "text":
                    "Manda um mint address SOL (base58). Read-only: devolvo passa/nao-passa "
                    "nos filtros de DEFESA — nunca 'compre X'. Decisao e risco sao seus."})
                continue
            mint = m.group(0)
            api("sendMessage", {"chat_id": chat, "text":
                f"rodando screen defensivo em {mint[:8]}… (~30-60s; gate 3 = 1 execucao pequena Dune)"})
            try:
                r = subprocess.run([PY, FO, mint], capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=300)
                out = (r.stdout or "").strip() or (r.stderr or "").strip() or "sem saida (erro no screen)"
            except subprocess.TimeoutExpired:
                out = "timeout no screen (>300s) — tenta de novo ou roda local"
            api("sendMessage", {"chat_id": chat, "text": out[:TG_MAX]})
            print(f"[{time.strftime('%H:%M')}] respondi consulta {mint[:8]}…")

if __name__ == "__main__":
    main()
