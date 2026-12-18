#!/usr/bin/env python3
"""
grounding_audit.py — LLM agent 数字接地审计（含安慰剂对照）

方法来源：arXiv:2610.30557 (Steward) §5.5 / 附录 "Numbers grounding"
  - 提取推理文本里的每个数字（排除小整数和年份）
  - 匹配 agent 的输入消息 / prompt 历史版本 / 它自己发出的字段
  - 两档匹配：strict（精确/四舍五入/截断） 与 derived（衍生量：比值/百分比/ATR倍数等）
  - **安慰剂对照**：把同一条 CoT 配对到别的时间点的输入，验证这个测试有区分力

为什么必须带安慰剂：
  没有安慰剂基线，「99.9% 接地」这个数字本身不可信——两位数百分比会偶然匹配。
  论文实测：真实配对 96.1%，安慰剂配对只有 22%。

用法：
  # 1) 审计一批 (cot_text, input_text) 对
  python3 grounding_audit.py audit --pairs pairs.jsonl

  # 2) 从 stdin 读单条
  echo '{"cot": "...", "input": "..."}' | python3 grounding_audit.py audit -

  # 3) 单条 + 安慰剂（提供多条不同时点的输入）
  python3 grounding_audit.py audit --cot-file c.txt --input-file i.txt --placebo i2.txt

pairs.jsonl 每行：{"cot": "...", "input": "...", "placebo": "..."(可选)}
                或 {"cot": "...", "inputs": ["...", "..."]}  (第一条为真输入，其余为安慰剂)

退出码：0 = 通过（接地率与安慰剂基线之间的差距 > --min-gap）
        1 = 接地率不具区分力（差距 <= min-gap，或没跑安慰剂）
"""

import argparse
import json
import math
import re
import sys

# ── 数字提取 ────────────────────────────────────────────────
# 排除小整数和年份（论文做法），避免 2/4/2024 这类数字造成偶然匹配
_YEAR_RE = re.compile(r"^(19|20)\d{2}$")
_NUM_RE = re.compile(r"(?<![\w.])[-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\w.])"
                      r"|(?<![\w.])[-+]?\d+(?:\.\d+)?%?"
                      r"|(?<![\w.])[-+]?\d*\.\d+(?![\w.])")


def extract_numbers(text):
    """抽出文本中的数字，返回规范化后的字符串集合。"""
    if not text:
        return set()
    out = set()
    for m in _NUM_RE.finditer(text):
        raw = m.group(0).strip()
        num = raw.rstrip("%").replace(",", "")
        try:
            val = float(num)
        except ValueError:
            continue
        if _YEAR_RE.match(num.rstrip(".0")):
            continue
        if abs(val) < 10 and "." not in num and "%" not in raw:
            continue  # 小整数
        # 规范化：整数存整数字符串，避免 1500.0 vs 1500 不匹配
        if val == int(val):
            out.add(str(int(val)))
        else:
            out.add(f"{val:g}")
    return out


def _variants(n):
    """一个数字的所有合理写法（考虑四舍五入/截断）。"""
    res = {n}
    try:
        val = float(n)
    except ValueError:
        return res
    if val == int(val):
        iv = int(val)
        res.add(str(iv))
        # 四舍五入到 1/10/100/1000
        for d in (1, 10, 100, 1000):
            r = round(val / d) * d
            if r == int(r):
                res.add(str(int(r)))
            else:
                res.add(f"{r:g}")
        # 截断到 1/10/100
        for d in (1, 10, 100):
            t = math.floor(val / d) * d
            res.add(str(int(t)) if t == int(t) else f"{t:g}")
    else:
        for nd in (1, 2, 3):
            res.add(f"{round(val, nd):g}")
            res.add(f"{math.floor(val * 10 ** nd) / 10 ** nd:g}")
    return {r for r in res if r}


# ── 衍生量识别（宽松档）────────────────────────────────────
# 论文的 derived matcher 额外接受：风险回报比、ATR倍数、百分比变化、权重、止损位、
# 以及文本中写出来的算式结果。
_DERIVED_HINT = re.compile(
    r"(risk|reward|ratio|multiple|atr|stop|percent|%|weight|change|yield|return|"
    r"=|\*|/|sum|total)", re.I)


def derived_context_present(cot_text, n, grounded_nums):
    """
    该数字是否是「可由已接地数字推导出来的衍生量」。

    论文的 derived matcher 接受：风险回报比、ATR倍数、百分比变化、权重、止损位，
    以及文本中写出来的算式结果。这些量**不会原样出现在输入里**，
    而是由输入里的数字算出来的。所以判据是：
      1) 数字附近有推导语境（比值/倍数/百分比/算式/止损等）；
      2) 同一语境窗口里**至少有一个已严格接地的数字**（即算式的一端有据）；
      3) 该数字能被窗口内的已接地数字通过常见运算（比值/乘积/差/百分比/ATR倍数）解释。
    """
    if not cot_text:
        return False
    for m in re.finditer(re.escape(n), cot_text):
        window = cot_text[max(0, m.start() - 100): m.end() + 100]
        if not _DERIVED_HINT.search(window):
            continue
        win_nums = extract_numbers(window)
        g = [x for x in win_nums if x in grounded_nums]
        if not g:
            continue
        try:
            target = float(n)
        except ValueError:
            continue
        for base in g:
            try:
                bv = float(base)
            except ValueError:
                continue
            if bv == 0:
                continue
            cands = {
                bv * 2, bv * 2.5, bv * 3, bv / 2, bv * 1.5,   # 倍数
                bv * 100, bv * 0.01, bv * 0.05, bv * 0.1,     # 百分比
                bv * 0.2, bv * 0.25,                          # 仓位权重
                abs(target - bv),                            # 差
            }
            for c in cands:
                if abs(c - target) < max(1e-9, abs(target) * 1e-3):
                    return True
        # 缩放写法：1500 vs "1.5k"
        for mult, suffix in ((1000, "k"), (1_000_000, "m"), (100, "h")):
            if abs(target / mult) >= 1:
                short = f"{target / mult:g}{suffix}"
                if short in window:
                    return True
    return False


# ── 接地判定 ───────────────────────────────────────────────
def ground_set(numbers, haystack, strict_only=True):
    """返回被接地的数字集合。haystack 可能是 str 或 list[str]。"""
    hay = haystack if isinstance(haystack, list) else [haystack]
    hay_nums = set()
    for h in hay:
        hay_nums |= extract_numbers(h)
    grounded = set()
    for n in numbers:
        for v in _variants(n):
            if v in hay_nums:
                grounded.add(n)
                break
    return grounded


def score_pair(cot, inputs, placebo_inputs=None):
    """
    inputs: list[str]，第 0 项为真实输入，其余视为安慰剂候选。
    返回单条样本的打分结果。
    """
    cot_nums = extract_numbers(cot)
    real_in = [inputs[0]] if inputs else []
    placebo_in = list(inputs[1:]) if len(inputs) > 1 else list(placebo_inputs or [])

    real_grounded = ground_set(cot_nums, real_in)
    strict_rate = len(real_grounded) / len(cot_nums) if cot_nums else 1.0

    # derived 档：宽松加上「语境可推导」
    derived_grounded = set(real_grounded)
    for n in cot_nums:
        if n in derived_grounded:
            continue
        if derived_context_present(cot, n, real_grounded):
            derived_grounded.add(n)
    derived_rate = len(derived_grounded) / len(cot_nums) if cot_nums else 1.0

    # 安慰剂：只用「非真实输入」的那部分，且必须至少有 1 条
    pb_inputs = [x for x in placebo_in if x not in real_in]
    if pb_inputs:
        pb_grounded = ground_set(cot_nums, pb_inputs)
        placebo_rate = len(pb_grounded) / len(cot_nums) if cot_nums else 1.0
    else:
        placebo_rate = None

    return {
        "n_numbers": len(cot_nums),
        "strict_grounded": len(real_grounded),
        "strict_rate": round(strict_rate, 4),
        "derived_grounded": len(derived_grounded),
        "derived_rate": round(derived_rate, 4),
        "placebo_rate": (round(placebo_rate, 4) if placebo_rate is not None else None),
        "ungrounded": sorted(cot_nums - derived_grounded),
    }


def aggregate(rows):
    n = len(rows)
    if n == 0:
        return {}
    tot = sum(r["n_numbers"] for r in rows)
    def wmean(key):
        if tot == 0:
            return 1.0
        return sum(r[key] * r["n_numbers"] for r in rows) / tot
    pb_rows = [r for r in rows if r["placebo_rate"] is not None]
    pb = (sum(r["placebo_rate"] * r["n_numbers"] for r in pb_rows)
          / sum(r["n_numbers"] for r in pb_rows)) if pb_rows and sum(
              r["n_numbers"] for r in pb_rows) else None
    return {
        "samples": n,
        "numbers_total": tot,
        "strict_rate": round(wmean("strict_rate"), 4),
        "derived_rate": round(wmean("derived_rate"), 4),
        "placebo_rate": (round(pb, 4) if pb is not None else None),
        "samples_with_placebo": len(pb_rows),
    }


# ── CLI ────────────────────────────────────────────────────
def load_pairs(args):
    pairs = []
    if args.cot_file:
        cot = open(args.cot_file, encoding="utf-8").read()
        inputs = []
        for f in args.input_file or []:
            inputs.append(open(f, encoding="utf-8").read())
        for f in args.placebo or []:
            inputs.append(open(f, encoding="utf-8").read())
        pairs.append({"cot": cot, "inputs": inputs})
        return pairs

    src = sys.stdin if args.pairs == "-" else open(args.pairs, encoding="utf-8")
    for line in src:
        line = line.strip()
        if not line:
            continue
        d = json.loads(line)
        cot = d.get("cot", "")
        if "inputs" in d:
            inputs = list(d["inputs"])
        else:
            inputs = [d.get("input", "")]
            if d.get("placebo"):
                inputs.append(d["placebo"])
        pairs.append({"cot": cot, "inputs": inputs})
    return pairs


def main():
    ap = argparse.ArgumentParser(description="LLM agent 数字接地审计（含安慰剂对照）")
    ap.add_argument("--pairs", help="pairs.jsonl 路径，或 - 表示 stdin")
    ap.add_argument("--cot-file")
    ap.add_argument("--input-file", action="append")
    ap.add_argument("--placebo", action="append")
    ap.add_argument("--min-gap", type=float, default=0.20,
                    help="真实接地率与安慰剂基线的最小差距")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if not (args.pairs or args.cot_file):
        ap.error("需要 --pairs 或 --cot-file")

    pairs = load_pairs(args)
    rows = []
    for p in pairs:
        inputs = p.get("inputs") or [""]
        rows.append(score_pair(p["cot"], inputs))

    agg = aggregate(rows)

    if args.json:
        print(json.dumps({"aggregate": agg, "rows": rows}, ensure_ascii=False, indent=2))
    else:
        print("── 数字接地审计 ──")
        print(f"样本数        : {agg.get('samples', 0)}")
        print(f"数字总数      : {agg.get('numbers_total', 0)}")
        print(f"严格接地率    : {agg.get('strict_rate', 0):.1%}")
        print(f"衍生量接地率  : {agg.get('derived_rate', 0):.1%}")
        if agg.get("placebo_rate") is not None:
            print(f"安慰剂基线    : {agg['placebo_rate']:.1%}  "
                  f"(n={agg['samples_with_placebo']})")
        else:
            print("安慰剂基线    : 无 —— 这个测试不具区分力，结论不可用")

        ungrounded = {}
        for r in rows:
            for n in r["ungrounded"]:
                ungrounded[n] = ungrounded.get(n, 0) + 1
        if ungrounded:
            print("\n未接地数字（Top 20，按出现次数）：")
            for n, c in sorted(ungrounded.items(), key=lambda x: -x[1])[:20]:
                print(f"  {n:>14}  ×{c}")
            print("\n分类提示：多数应落在「仓位公式中间量」或「自选触发档位」；")
            print("          第三类（真实价格/指标对不上）才是候选伪造。")

    # 判定
    if agg.get("placebo_rate") is None:
        print("\n[FAIL] 未跑安慰剂对照 → 接地率数字不可信（缺区分力证明）")
        return 1
    gap = agg["strict_rate"] - agg["placebo_rate"]
    print(f"\n区分力差距    : {gap:.1%} (阈值 {args.min_gap:.0%})")
    if gap <= args.min_gap:
        print("[FAIL] 真实接地率与安慰剂基线差距不足 → 测试无区分力")
        return 1
    print("[PASS] 测试具区分力")
    return 0


if __name__ == "__main__":
    sys.exit(main())
