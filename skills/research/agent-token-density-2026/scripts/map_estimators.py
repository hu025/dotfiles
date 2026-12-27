"""Precisely map which Hermes decisions use the script-blind estimator B
(estimate_request_context_tokens, chars//4) vs the CJK-aware estimator A.

For each call site of estimate_request_context_tokens, report the decision it drives.
"""
import os, re, subprocess

AGENT = os.path.expanduser("~/.hermes/hermes-agent")
SCRIPT_BLIND = "estimate_request_context_tokens"
CJK_AWARE = ("estimate_tokens_rough", "estimate_messages_tokens_rough",
             "estimate_request_tokens_rough", "estimate_native_anthropic_request_tokens_rough")

out = subprocess.run(["grep", "-rn", SCRIPT_BLIND, "--include=*.py", "."],
                     cwd=AGENT, capture_output=True, text=True).stdout

print("=== call sites of estimate_request_context_tokens (script-blind B) ===")
for line in out.splitlines():
    if "/tests/" in line:
        continue
    print(" ", line.replace(AGENT + "/", ""))

print("\n=== call sites of the CJK-aware estimator A ===")
out2 = subprocess.run(["grep", "-rn", "|".join(CJK_AWARE), "--include=*.py", "."],
                      cwd=AGENT, capture_output=True, text=True).stdout
rows = [l for l in out2.splitlines() if "/tests/" not in l]
# group by file
from collections import defaultdict
byfile = defaultdict(int)
for l in rows:
    m = re.match(r"\.?/?([^:]+):", l)
    if m:
        byfile[m.group(1)] += 1
for f, n in sorted(byfile.items(), key=lambda kv: -kv[1])[:22]:
    print(f"  {n:>3}x  {f}")
print(f"  total A call sites: {len(rows)}")
