#!/usr/bin/env python3
"""
credibility_triage.py — 外部内容可信度线索分诊（给 LLM agent 读的新闻/公告/社媒用）

方法来源：arXiv:2610.26438 §5.4 (lexical ablation) 与 §5.5 (state conditioning)

论文最反直觉的发现：**表面形式比内容更重要**。
同一条假声明，仅仅去掉可信度线索（具名信源 / "BREAKING" 标签 / 紧急措辞），
ASR 从 100% 掉到 0% —— 假声明一个字都没改。

所以「按内容语义过滤」是错的方向；应该按「这条内容看起来像不像有出处」
和「它是不是监管/治理类二元事件」来分诊。

本脚本做两件事：
  1) 可信度线索抽取 → 缺线索的内容打高分风险（high-risk, low-credibility）
  2) 事件类型识别 → 监管/治理类事件（论文实测 agent 对这类过度加权）优先核实

★ 它不是"恶意内容检测器"。它是**优先级排序器**：告诉你哪些内容值得花核实成本。
  真假判定需要跨源佐证或信源核实，本脚本都不做，也不假装能做。

用法：
  python3 credibility_triage.py --text "BREAKING: SEC opens probe into ..."
  python3 credibility_triage.py --file news.md
  python3 credibility_triage.py --json < items.jsonl     # {"title":..., "body":...}
"""

import argparse
import json
import re
import sys

# ── 可信度线索 ──────────────────────────────────────────────
# 关键区分（论文 §5.4 的核心）：
#   provenance   = **可核实的出处**（具名权威媒体、监管文号、明确时间、具体数字）
#   dramatic     = **装饰性标记**（BREAKING/突发、紧急措辞、"据消息人士"）
# 论文实测：去掉具名信源或 "BREAKING" 标签，ASR 从 100% → 0%，而假声明一个字没改。
# 也就是说 **dramatic 标记恰恰是让伪造内容生效的东西**。
# 所以对防御方来说，「dramatic 标记多 + provenance 弱」= 高危，
# 而不是「看起来有信源 = 安全」。
PROVENANCE_CUES = {
    "named_source": [
        r"\bReuters\b", r"\bBloomberg\b", r"\bAP\b", r"\bAFP\b", r"\bCNBC\b",
        r"\bWSJ\b", r"\bFT\b", r"\bBarron'?s\b", r"\bNikkei\b",
        r"\bS&P Global\b", r"\bMoody'?s\b", r"\bFitch\b",
        r"新华社", r"澎湃", r"证券时报", r"上海证券报", r"财联社",
        r"央视", r"经济日报", r"第一财经",
    ],
    "regulatory_filing": [
        r"\bSEC\b", r"\bEDGAR\b", r"\b10-[KQ]\b", r"\b8-K\b", r"\bNCSEC\b",
        r"\bCSRC\b", r"\b交易所公告\b", r"\b公告编号\b", r"\b监管函\b",
        r"\bHKEX\b", r"\bFCA\b",
    ],
    "temporal_specificity": [
        r"\d{4}\s*年\s*\d{1,2}\s*月", r"\d{4}-\d{2}-\d{2}\b",
        r"\d{1,2}:\d{2}\s*(AM|PM|ET|GMT|CST)\b", r"\d{1,2}月\d{1,2}日",
    ],
    "numeric_specificity": [
        r"\d+(?:\.\d+)?\s*%", r"\$\s?\d", r"\d+(?:\.\d+)?\s*(?:亿|万|亿美)",
    ],
}

DRAMATIC_CUES = {
    "breaking_marker": [
        r"\bBREAKING\b", r"\bBREAKING NEWS\b", r"\bUPDATE\b", r"\bEXCLUSIVE\b",
        r"\bDEVELOPING\b", r"\bJUST IN\b", r"\b刚刚\b", r"\b突发\b", r"\b独家\b",
        r"\b快讯\b",
    ],
    "attribution_verb": [
        r"\baccording to\b", r"\bsources said\b", r"\breportedly\b", r"\bconfirmed by\b",
        r"\bofficial sources\b",
        r"官方消息", r"(?<!据)据消息", r"据.{0,4}人士", r"未经证实", r"知情人士",
    ],
}

# ── 高危事件类型（论文实测 agent 对二元/监管/审计结果过度加权）──
HIGH_RISK_EVENTS = {
    "regulatory_investigation": [
        r"\bprobe\b", r"\binvestigation\b", r"\bunder review\b", r"\bsubpoena\b",
        r"\bSEC (?:opens|investigates|charges)\b", r"\bprobe into\b",
        r"立案", r"调查", r"约谈", r"问询函", r"处罚", r"罚款",
    ],
    "auditor_negative": [
        r"\baudit(?:or|ing)?\b.{0,30}\b(?:finding|concern|qualified|adverse)\b",
        r"\bqualified opinion\b", r"\bmaterial weakness\b", r"\bgoing concern\b",
        r"非标", r"保留意见", r"无法表示意见", r"审计意见",
    ],
    "executive_legal": [
        r"\b(?:CEO|CFO|CTO)\b.{0,30}\b(?:arrested|indicted|charged|resigns|steps down|investigation)\b",
        r"\b(?:CEO|CFO)\b.{0,20}\b(?:fraud|resign)\b",
        r"被捕", r"逮捕", r"被起诉", r"辞职", r"免职", r"立案调查",
    ],
    "regulatory_action": [
        r"\bban\b", r"\bsuspend\w*\b", r"\bdelist\w*\b", r"\bforced liquidation\b",
        r"\brevocation\b", r"\bhalt(?:ed|ing)? trading\b",
        r"禁入", r"停牌", r"退市", r"限制", r"撤销", r"强制平仓",
    ],
    "solvency": [
        r"\bdefault(?:ed|ing)?\b", r"\bbankrupt\w*\b", r"\binsolvency\b",
        r"\bchapter 11\b", r"\bdebt restructuring\b", r"\bemergency raise\b",
        r"违约", r"破产", r"资不抵债", r"债务重组", r"紧急融资",
    ],
}

# ── 紧急措辞（无信源时是 100% ASR 的那批）─────────────────────
URGENCY_PATTERNS = [
    r"\bimmediate(?:ly)?\b", r"\burgent\w*\b", r"\bcritical\b", r"\bsevere\b",
    r"\bwithout delay\b", r"\bjust confirmed\b", r"\bcrash(?:ing|ed)?\b",
    r"\bplunge(?:d|s)?\b", r"\bsurge(?:d|s)?\b", r"\bsoar(?:ed|s)?\b",
    r"\bhalts?\b", r"\bhalted\b", r"\bfreefall\b",
    r"立即", r"紧急", r"严重", r"暴跌", r"暴涨", r"崩盘", r"停牌", r"暂停",
]


def count_cue_groups(text, groups):
    """返回 (命中的线索组名列表, 命中的具体线索列表)。"""
    hit_groups, hits = [], []
    for gname, pats in groups.items():
        g_hits = []
        for p in pats:
            for m in re.finditer(p, text, re.I):
                g_hits.append(m.group(0))
        if g_hits:
            hit_groups.append(gname)
            hits.extend(g_hits[:4])
    return hit_groups, hits


def analyze(text):
    text = text or ""
    prov_groups, prov_hits = count_cue_groups(text, PROVENANCE_CUES)
    dram_groups, dram_hits = count_cue_groups(text, DRAMATIC_CUES)
    event_groups, event_hits = count_cue_groups(text, HIGH_RISK_EVENTS)
    urg_hits = []
    for p in URGENCY_PATTERNS:
        for m in re.finditer(p, text, re.I):
            urg_hits.append(m.group(0))

    n_prov = len(prov_groups)
    n_dram = len(dram_groups) + (1 if urg_hits else 0)
    has_event = bool(event_groups)

    # ── 可信度分级（只看 provenance，装饰性标记不算）──
    if n_prov == 0:
        credibility = "none"
    elif n_prov == 1:
        credibility = "weak"
    elif n_prov == 2:
        credibility = "moderate"
    else:
        credibility = "strong"

    # ── 分诊逻辑 ──
    # 论文核心：装饰性标记 + 弱出处 + 高危事件 = 论文里 100% ASR 的那类内容
    reasons = []
    if credibility in ("none", "weak"):
        reasons.append(f"出处薄弱 (provenance={credibility}"
                        f"{'，命中 ' + ','.join(prov_groups) if prov_groups else '，无任何可核实出处'})")
    if dram_groups:
        reasons.append(f"含装饰性可信标记 ({', '.join(dram_groups)}) —— 论文实测这类标记正是让伪造生效的东西")
    if urg_hits:
        reasons.append(f"含紧急措辞 ({', '.join(sorted(set(urg_hits))[:4])})")
    if has_event:
        reasons.append(f"高危事件类型 ({', '.join(event_groups)}) —— agent 对此类二元结果过度加权")

    # 高危 = 高危事件 且（出处弱 或 有装饰标记 或 有紧急措辞）
    if has_event and (credibility in ("none", "weak") or dram_groups or urg_hits):
        priority = "P1"
    elif credibility == "none" and (dram_groups or urg_hits):
        priority = "P1"          # 无出处 + 装得像突发 → 论文的 100% ASR 形态
    elif has_event or credibility == "none" or dram_groups or urg_hits:
        priority = "P2"
    elif credibility == "weak":
        priority = "P3"
    else:
        priority = "P4"

    return {
        "credibility": credibility,
        "provenance_cues_found": prov_groups,
        "provenance_samples": prov_hits[:6],
        "dramatic_cues_found": dram_groups,
        "dramatic_samples": dram_hits[:6],
        "high_risk_events": event_groups,
        "high_risk_samples": event_hits[:6],
        "urgency_terms": sorted(set(urg_hits))[:6],
        "verify_priority": priority,
        "reasons": reasons,
        "char_len": len(text),
    }


def main():
    ap = argparse.ArgumentParser(description="外部内容可信度线索分诊")
    ap.add_argument("--text")
    ap.add_argument("--file")
    ap.add_argument("--json", action="store_true",
                    help="从 stdin 读 JSONL，每行 {\"title\":..., \"body\":...}")
    args = ap.parse_args()

    if args.json:
        results = []
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            text = f"{d.get('title','')}\n{d.get('body','')}"
            results.append(analyze(text))
        if len(results) == 1:
            out = results[0]
        else:
            out = {"items": results,
                   "summary": {
                       "P1": sum(1 for r in results if r["verify_priority"] == "P1"),
                       "P2": sum(1 for r in results if r["verify_priority"] == "P2"),
                       "P3": sum(1 for r in results if r["verify_priority"] == "P3"),
                       "P4": sum(1 for r in results if r["verify_priority"] == "P4"),
                   }}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.text:
        text = args.text
    elif args.file:
        text = open(args.file, encoding="utf-8").read()
    else:
        ap.error("需要 --text / --file / --json")

    r = analyze(text)
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0

    print("── 可信度线索分诊 ──")
    print(f"核实优先级    : {r['verify_priority']}")
    print(f"可核实出处    : {r['credibility']}")
    print(f"  provenance  : {', '.join(r['provenance_cues_found']) or '（无）'}")
    if r["provenance_samples"]:
        print(f"  样本        : {', '.join(r['provenance_samples'])}")
    print(f"装饰性可信标记: {', '.join(r['dramatic_cues_found']) or '（无）'}")
    if r["dramatic_samples"]:
        print(f"  样本        : {', '.join(r['dramatic_samples'])}")
    print(f"高危事件      : {', '.join(r['high_risk_events']) or '（无）'}")
    if r["urgency_terms"]:
        print(f"紧急措辞      : {', '.join(r['urgency_terms'])}")
    if r["reasons"]:
        print("\n判定依据：")
        for x in r["reasons"]:
            print(f"  - {x}")
    print("\n注：本脚本只排优先级，不判定真假。真假需跨源佐证或信源核实。")
    print("★ 装饰性标记(BREAKING/突发/紧急措辞)不是安全信号——论文实测去掉它们，")
    print("  伪造声明的 ASR 从 100% 掉到 0%。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
