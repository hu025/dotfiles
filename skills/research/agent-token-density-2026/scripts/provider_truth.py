"""Get REAL ground truth from the actual provider route the agent uses.
Send the same text in 3 scripts and read usage.prompt_tokens back.
"""
import json, os, urllib.request, sys

# read key from ~/.hermes/.env without echoing it
key = None
with open(os.path.expanduser("~/.hermes/.env"), encoding="utf-8") as fh:
    for line in fh:
        if line.startswith("MINIMAX_API_KEY="):
            key = line.split("=", 1)[1].strip().strip('"').strip("'")
            break
if not key:
    print("NO MINIMAX_API_KEY in ~/.hermes/.env")
    raise SystemExit(1)

URL = "https://api.minimax.chat/v1/chat/completions"
MODEL = "MiniMax-M3.1-Flash"

CN = ("今天下午我要把规则怪谈的第二十一章写完。殡仪馆的沈渡在解剖室检查那具遗体，"
      "发现伤口边缘有异常的烧灼痕迹，这意味着这个人并不是刚刚死去的。"
      "他把手术灯往下调了半格，重新戴上手套，动作很轻，像怕吵醒谁。") * 3
EN = ("This afternoon I need to finish chapter twenty-one of the rule-horror novel. "
      "Shen Du is in the morgue examining the body and notices an unusual burn mark "
      "along the wound edge, which means this person did not die just now. "
      "He turns the surgical lamp down half a notch and puts his gloves back on slowly.") * 3
MIX = ("我先调用 terminal 工具检查 ~/.hermes/skills 目录，确认 agent-tool-arg-repair 的脚本"
       "是否已落地，然后运行 python3 audit.py --json 收集 JSON 报告，最后写入 /tmp/out.json。") * 3
JSON_BLOB = ('{"id": 1, "name": "record-1", "tags": ["a","b","c"], "ok": true, "v": [1,2,3]},\n') * 20

sys.path.insert(0, os.path.expanduser("~/.hermes/hermes-agent"))
from agent.model_metadata import estimate_tokens_rough as est_a
from agent.chat_completion_helpers import estimate_request_context_tokens as est_b

def probe(name, text):
    body = {
        "model": MODEL,
        "messages": [{"role": "user", "content": text}],
        "max_tokens": 1,
    }
    req = urllib.request.Request(
        URL, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            d = json.loads(r.read())
    except Exception as e:
        body_txt = getattr(e, "read", lambda: b"")()
        print(f"{name}: ERROR {type(e).__name__} {e} {body_txt[:200]}")
        return
    u = d.get("usage") or {}
    pt = u.get("prompt_tokens")
    a = est_a(text); b = est_b([{"role": "user", "content": text}])
    print(f"{name:<12} chars={len(text):<6} provider_prompt_tokens={pt}  A={a}  B={b}"
          f"   A/real={a/pt:.2f}  B/real={b/pt:.2f}" if pt else f"{name}: no usage {d}")

for nm, t in (("cn", CN), ("en", EN), ("mixed", MIX), ("dense_json", JSON_BLOB)):
    probe(nm, t)
