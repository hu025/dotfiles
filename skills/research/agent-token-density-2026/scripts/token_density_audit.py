#!/usr/bin/env python3
"""token_density_audit.py — measure how far Hermes' token ESTIMATORS drift from a real
tokenizer, per script class, and whether that drift reaches a DECISION.

Two estimators ship in Hermes today:

  A) agent.model_metadata.estimate_tokens_rough
       CJK-aware: dense CJK/Hangul/Kana codepoints ~1 token each, remainder bytes/4.
  B) agent.chat_completion_helpers.estimate_request_context_tokens
       script-blind: total chars // 4  (the "stale-call detector" / wire estimate)

B is what actually feeds:
  - agent/chat_completion_helpers.py  stale-timeout scaling (est_tokens)
  - agent/chat_completion_helpers.py  codex stale timeout floor (est_tokens)
  - agent/turn_api_request.py:290      window-fit check ("does this request fit?")
  - agent/prompt_cache_lifecycle/in_flight.py  request_split() -> cached/uncached split
  - agent/chat_completion_local.py:94  local-route accounting
  - agent/chat_completion_stream_monitor.py:611

Ground truth = tiktoken o200k_base (the closest public BPE for modern OpenAI-style
tokenizers), which is also the tokenizer the Hermes issue reporter calibrated against.

Axes:
  D1 estimator drift vs ground truth, per script class (cn / mixed / en / dense-json / code)
  D2 which decisions consume the script-blind estimator, and the drift that reaches them
  D3 the "language-dependent policy" property: two identical-size sessions, one in
      Chinese and one in English, get DIFFERENT compaction decisions
  D4 the safe-side property: a trigger estimator should OVER-count, not under-count

Usage:
  python3 token_density_audit.py [--json] [--no-tiktoken]
Exit code 0 even when gaps are found (the gaps are the point); 1 only on script error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

AGENT_ROOT = os.path.expanduser("~/.hermes/hermes-agent")
if AGENT_ROOT not in sys.path:
    sys.path.insert(0, AGENT_ROOT)

try:
    from agent.model_metadata import estimate_tokens_rough as est_a
    from agent.chat_completion_helpers import estimate_request_context_tokens as est_b
    HAVE_HERMES = True
except Exception as e:  # pragma: no cover
    print(f"ERROR: cannot import Hermes estimators: {e}", file=sys.stderr)
    raise SystemExit(1)


# ------------------------------------------------------------------ samples
SAMPLES = {
    "cn_prose": (
        "今天下午我要把规则怪谈的第二十一章写完。殡仪馆的沈渡在解剖室检查那具遗体，"
        "发现伤口边缘有异常的烧灼痕迹——这意味着这个人并不是刚刚死去的。"
        "他把手术灯往下调了半格，重新戴上手套，动作很轻，像怕吵醒谁。"
    ),
    "cn_tool_output": (
        "root 1234 0 2026-12-26 04:00 磁盘使用率 82%，可用 11GB。\n"
        "警告：缓存目录占用过大，建议清理旧的 checkpoint 文件。\n"
        "已删除 128 个历史 checkpoint，释放 4.2GB 空间。"
    ),
    "mixed_cn_en": (
        "我先调用 terminal 工具检查 ~/.hermes/skills 目录，确认 agent-tool-arg-repair 的脚本"
        "是否已落地，然后运行 python3 audit.py --json 收集 JSON 报告，最后把结果写入 /tmp/out.json。"
    ),
    "en_prose": (
        "This afternoon I need to finish chapter twenty-one of the rule-horror novel. "
        "Shen Du is in the morgue examining the body and notices an unusual burn mark "
        "along the wound edge, which means this person did not die just now."
    ),
    "dense_json": (
        '{"id": 1, "name": "record-1", "tags": ["a","b","c"], "ok": true, "v": [1,2,3]},\n'
        '{"id": 2, "name": "record-2", "tags": ["d","e","f"], "ok": false, "v": [4,5,6]},\n'
    ) * 12,
    "code": (
        "def main() -> None:\n"
        "    parser = argparse.ArgumentParser(description='audit')\n"
        "    parser.add_argument('--json', action='store_true', help='json output')\n"
        "    args = parser.parse_args()\n"
        "    print(json.dumps({'ok': True}) if args.json else 'ok')\n"
    ),
}

# Scripts that are dense but NOT in the CJK block (the "ASCII punctuation" plane the
# Hermes issue reporter raised: dense JSON tokenizes near ~2 chars/token, not ~4).
DENSE_ASCII = ("dense_json", "code")


# ------------------------------------------------------------------ ground truth
def _make_tiktoken_encoder():
    try:
        import tiktoken
    except Exception:
        return None, None
    for name in ("o200k_base", "cl100k_base"):
        try:
            enc = tiktoken.get_encoding(name)
            return enc, name
        except Exception:
            continue
    return None, None


def true_tokens(enc, text: str) -> int:
    """Real token count. tiktoken's `encode` has no add_special_tokens kwarg;
    `encode_ordinary` is the no-BOS/EOS variant we want for plain-text pricing."""
    if enc is None:
        return -1
    try:
        return len(enc.encode_ordinary(text))
    except AttributeError:
        return len(enc.encode(text))


# ------------------------------------------------------------------ axes
def axis_d1(enc) -> list:
    """Estimator drift vs ground truth, per script class.

    `gt` is None (not -1) when no tokenizer is available, so every derived ratio
    is None too. Returning a sentinel -1 used to produce `a_error_pct: -49000.0`
    and a findings line reading "undercounts dense_json by 49000.0%" — a
    fabricated number that looked like a measurement. Without ground truth the
    only honest output is the relative A-vs-B comparison.
    """
    rows = []
    for name, text in SAMPLES.items():
        gt = true_tokens(enc, text)
        gt = gt if gt and gt > 0 else None
        a = est_a(text)
        b = est_b([{"role": "user", "content": text}])
        rows.append({
            "sample": name,
            "chars": len(text),
            "ground_truth": gt,
            "est_a_cjk_aware": a,
            "est_b_script_blind": b,
            "a_ratio": round(a / gt, 3) if gt else None,
            "b_ratio": round(b / gt, 3) if gt else None,
            "a_error_pct": round((a - gt) / gt * 100, 1) if gt else None,
            "b_error_pct": round((b - gt) / gt * 100, 1) if gt else None,
            # Always available, ground truth or not: how the two estimators
            # disagree with each other. This is the signal that survives a
            # missing tokenizer.
            "b_over_a": round(b / a, 3) if a else None,
        })
    return rows


def axis_d2() -> list:
    """Which Hermes decisions consume the script-blind estimator B."""
    checks = [
        ("agent/chat_completion_helpers.py", "stale-timeout scaling (est_tokens)"),
        ("agent/chat_completion_helpers.py", "codex stale timeout floor (est_tokens)"),
        ("agent/turn_api_request.py", "window-fit check: does the request fit the model window"),
        ("agent/prompt_cache_lifecycle/in_flight.py", "request_split -> cached/uncached token split"),
        ("agent/chat_completion_local.py", "local-route context accounting"),
        ("agent/chat_completion_stream_monitor.py", "stream monitor context estimate"),
    ]
    out = []
    for rel, what in checks:
        path = os.path.join(AGENT_ROOT, rel)
        present = os.path.exists(path)
        consumer = False
        if present:
            with open(path, encoding="utf-8", errors="replace") as fh:
                consumer = "estimate_request_context_tokens" in fh.read()
        out.append({"file": rel, "decision": what, "file_exists": present,
                    "consumes_script_blind_estimator": consumer})
    return out


def axis_d3(enc) -> dict:
    """Language-dependent policy: identical char count, different estimated tokens.

    Builds a cn string and an en string with the SAME character count and shows the
    estimator gap. A trigger that prices Chinese at 1/4 of English means a Chinese
    session gets a different compaction policy from an English one of equal size.
    """
    # 400 chars each
    cn = ("今天下午我要把规则怪谈的第二十一章写完，殡仪馆的沈渡在解剖室检查遗体，"
          "发现伤口边缘有烧灼痕迹，这意味着这个人并不是刚刚死去的。他重新戴上手套。"
          ) * 3
    en = ("This afternoon I must finish chapter twenty-one of the novel. In the morgue "
          "Shen Du examines the body and finds a strange burn mark along the wound edge, "
          "which means the person did not die just now. He puts his gloves back on slowly."
          ) * 3
    cn = cn[:400]
    en = en[:400]

    def _gt(text):
        g = true_tokens(enc, text)
        return g if g and g > 0 else None

    out = {
        "chars_each": 400,
        "cn": {"ground_truth": _gt(cn), "est_a": est_a(cn),
               "est_b": est_b([{"role": "user", "content": cn}])},
        "en": {"ground_truth": _gt(en), "est_a": est_a(en),
               "est_b": est_b([{"role": "user", "content": en}])},
    }
    out["b_policy_ratio_cn_over_en"] = round(
        out["cn"]["est_b"] / max(1, out["en"]["est_b"]), 3)
    out["a_policy_ratio_cn_over_en"] = round(
        out["cn"]["est_a"] / max(1, out["en"]["est_a"]), 3)
    # None, not -1.0, when there is no tokenizer — see axis_d1's note.
    cn_gt, en_gt = out["cn"]["ground_truth"], out["en"]["ground_truth"]
    out["gt_ratio_cn_over_en"] = (
        round(cn_gt / en_gt, 3) if cn_gt and en_gt else None)
    return out


def axis_d4(rows) -> dict:
    """Safe-side property: a TRIGGER estimator should over-count, never under-count.

    Under-count means the session believes it is below the trigger while the provider
    is above it -> the provider rejects the request (HTTP 400 context_length_exceeded).
    """
    under = [r for r in rows if r["b_ratio"] is not None and r["b_ratio"] < 1.0]
    over = [r for r in rows if r["b_ratio"] is not None and r["b_ratio"] >= 1.0]
    worst = min(under, key=lambda r: r["b_ratio"]) if under else None
    if not rows:
        verdict = "no samples"
    elif all(r["b_ratio"] is None for r in rows):
        # No tokenizer: we cannot claim undercounting, we can only report that
        # B disagrees with the CJK-aware estimator A. Claiming "UNSAFE" here
        # would be asserting a number we never measured.
        verdict = ("UNDETERMINED — no ground-truth tokenizer available; "
                   "see b_over_a for the A-vs-B disagreement, which is not a "
                   "safety verdict")
    elif under:
        verdict = "UNSAFE (script-blind estimator undercounts trigger inputs)"
    else:
        verdict = "safe on this sample set"
    return {
        "b_undercounts": [r["sample"] for r in under],
        "b_overcounts_or_exact": [r["sample"] for r in over],
        "worst_undercount": worst,
        "verdict": verdict,
        "ground_truth_available": any(r["b_ratio"] is not None for r in rows),
        # Relative disagreement, valid with or without a tokenizer.
        "b_over_a": {r["sample"]: r["b_over_a"] for r in rows},
    }


# ------------------------------------------------------------------ main
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-tiktoken", action="store_true")
    args = ap.parse_args()

    enc, enc_name = (None, None) if args.no_tiktoken else _make_tiktoken_encoder()

    report = {
        "ground_truth_tokenizer": enc_name or "UNAVAILABLE (install tiktoken for real ratios)",
        "hermes_estimators": {
            "A": "agent.model_metadata.estimate_tokens_rough (CJK-aware)",
            "B": "agent.chat_completion_helpers.estimate_request_context_tokens (script-blind chars//4)",
        },
    }

    if enc is None:
        print("WARNING: tiktoken unavailable — ratios will be null (relative A/B still shown).",
              file=sys.stderr)

    rows = axis_d1(enc)
    report["D1_estimator_drift"] = rows
    report["D2_decision_consumers"] = axis_d2()
    report["D3_language_dependent_policy"] = axis_d3(enc)
    report["D4_safe_side"] = axis_d4(rows)

    # ---- findings
    findings = []
    for r in rows:
        if r["b_ratio"] is not None and r["b_ratio"] < 0.95:
            findings.append(
                f"script-blind estimator undercounts {r['sample']} by "
                f"{(1 - r['b_ratio']) * 100:.1f}% (est {r['est_b_script_blind']} vs real {r['ground_truth']})")
    # With no ground truth, report the A-vs-B disagreement instead of nothing —
    # but phrase it as a disagreement, not as a measured undercount.
    if not findings and not any(r["b_ratio"] is not None for r in rows):
        for r in rows:
            if r["b_over_a"] is not None and r["b_over_a"] < 0.75:
                findings.append(
                    f"no ground truth: estimator B prices {r['sample']} at "
                    f"{r['b_over_a']:.2f}x the CJK-aware estimator A "
                    f"(B={r['est_b_script_blind']} vs A={r['est_a_cjk_aware']}) — "
                    f"a disagreement between estimators, not a measured error")
    a_ok = (all(r["a_ratio"] is None or 0.8 <= r["a_ratio"] <= 1.3 for r in rows)
            and any(r["a_ratio"] is not None for r in rows))
    report["findings"] = findings
    report["estimator_a_is_acceptable"] = a_ok if any(
        r["a_ratio"] is not None for r in rows) else "UNDETERMINED (no ground truth)"
    report["summary"] = {
        "undercounting_samples": len(report["D4_safe_side"]["b_undercounts"]),
        "total_samples": len(rows),
        "ground_truth_available": report["D4_safe_side"]["ground_truth_available"],
        "decision_consumers_on_script_blind": sum(
            1 for c in report["D2_decision_consumers"] if c["consumes_script_blind_estimator"]),
        "decision_consumers_total": len(report["D2_decision_consumers"]),
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    def _fmt(v, w, spec="{:>9.2f}"):
        return spec.format(v) if v is not None else " " * (w - 1) + "-"

    print("=" * 74)
    print(f"Token density audit — ground truth: {report['ground_truth_tokenizer']}")
    print("=" * 74)
    print("\n[D1] Estimator drift vs ground truth")
    hdr = (f"{'sample':<16}{'chars':>7}{'real':>8}{'A(cjk)':>9}{'B(blind)':>10}"
           f"{'A/real':>9}{'B/real':>9}{'B/A':>8}")
    print(hdr)
    for r in rows:
        gt = r["ground_truth"] if r["ground_truth"] is not None else "-"
        print(f"{r['sample']:<16}{r['chars']:>7}{gt:>8}"
              f"{r['est_a_cjk_aware']:>9}{r['est_b_script_blind']:>10}"
              f"{_fmt(r['a_ratio'], 9)}{_fmt(r['b_ratio'], 9)}"
              f"{_fmt(r['b_over_a'], 8)}")

    print("\n[D2] Decisions consuming the script-blind estimator")
    for c in report["D2_decision_consumers"]:
        mark = "YES" if c["consumes_script_blind_estimator"] else "no "
        print(f"  [{mark}] {c['file']:<48} {c['decision'][:60]}")

    d3 = report["D3_language_dependent_policy"]
    print("\n[D3] Language-dependent policy (same char count, different verdict)")
    print(f"  chars each: {d3['chars_each']}")
    for k in ("cn", "en"):
        gt = d3[k]["ground_truth"] if d3[k]["ground_truth"] is not None else "-"
        print(f"  {k.upper()}: real={gt:>6}  A={d3[k]['est_a']:>6}  B={d3[k]['est_b']:>6}")
    gt_ratio = d3["gt_ratio_cn_over_en"]
    print(f"  B prices CN/EN at {d3['b_policy_ratio_cn_over_en']}x  "
          f"(A: {d3['a_policy_ratio_cn_over_en']}x, real: "
          f"{gt_ratio if gt_ratio is not None else 'unavailable'})")

    d4 = report["D4_safe_side"]
    print("\n[D4] Safe-side check (a trigger must not undercount)")
    print(f"  undercounts: {d4['b_undercounts'] or 'none'}")
    print(f"  verdict: {d4['verdict']}")
    if d4["worst_undercount"]:
        w = d4["worst_undercount"]
        print(f"  worst: {w['sample']} est {w['est_b_script_blind']} vs real "
              f"{w['ground_truth']} ({w['b_error_pct']}%)")

    print("\nFINDINGS")
    if findings:
        for f in findings:
            print(f"  - {f}")
    else:
        print("  - none")
    print(f"\n  estimator A acceptable: {report['estimator_a_is_acceptable']}")
    print(f"  summary: {json.dumps(report['summary'], ensure_ascii=False)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
