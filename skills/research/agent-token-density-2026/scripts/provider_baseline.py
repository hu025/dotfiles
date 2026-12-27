"""Baseline probe: isolate per-request framing overhead from the text cost."""
import json, os, urllib.request, sys

key = None
with open(os.path.expanduser("~/.hermes/.env"), encoding="utf-8") as fh:
    for line in fh:
        if line.startswith("MINIMAX_API_KEY="):
            key = line.split("=", 1)[1].strip().strip('"').strip("'")
            break
if not key:
    raise SystemExit("NO KEY")

URL = "https://api.minimax.chat/v1/chat/completions"
MODEL = "MiniMax-M3.1-Flash"

def pt(text):
    body = {"model": MODEL, "messages": [{"role": "user", "content": text}], "max_tokens": 1}
    req = urllib.request.Request(URL, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=90) as r:
        d = json.loads(r.read())
    return (d.get("usage") or {}).get("prompt_tokens")

base = pt("x")
print(f"BASELINE (1 char) = {base} tokens\n")

sys.path.insert(0, os.path.expanduser("~/.hermes/hermes-agent"))
from agent.model_metadata import estimate_tokens_rough as est_a
from agent.chat_completion_helpers import estimate_request_context_tokens as est_b

CN = "今天下午我要把规则怪谈的第二十一章写完，殡仪馆的沈渡在解剖室检查遗体。" * 10
EN = ("This afternoon I must finish chapter twenty-one of the rule-horror novel in the morgue. " * 30)
JSON_BLOB = ('{"id": 1, "name": "record-1", "tags": ["a","b","c"], "ok": true, "v": [1,2,3]},\n') * 20

print(f"{'sample':<12}{'chars':>7}{'raw_pt':>8}{'net_pt':>8}{'net/char':>10}{'A':>7}{'B':>7}{'A/net':>8}{'B/net':>8}")
for nm, t in (("cn", CN), ("en", EN), ("dense_json", JSON_BLOB)):
    p = pt(t)
    net = p - base
    a, b = est_a(t), est_b([{"role": "user", "content": t}])
    print(f"{nm:<12}{len(t):>7}{p:>8}{net:>8}{net/len(t):>10.3f}{a:>7}{b:>7}"
          f"{a/net:>8.2f}{b/net:>8.2f}")
