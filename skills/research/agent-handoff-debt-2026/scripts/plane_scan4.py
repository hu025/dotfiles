#!/usr/bin/env python3
"""plane_scan4 — 7th keyword group. Find research planes with ZERO coverage in
(a) the research queue (topics + new_entries + note) and
(b) all non-vendored SKILL.md docs.

Reuses the plane_scan3 harness shape. Prints raw + filtered counts so a TRUE
blank can be distinguished from a blank created by our own vendored filter.
"""
import json, os, re, glob

ROOT = os.path.expanduser("~")
QUEUE = os.path.join(ROOT, ".hermes/self-improvement/research_queue.json")
SKILL_DIRS = [os.path.join(ROOT, "dotfiles/skills"), os.path.join(ROOT, ".hermes/skills")]

PLANES = [
    ("skill_staleness", "技能陈旧层 (skill doc decay / stale skill / drift between skill doc and reality)",
     ["skill decay", "stale skill", "skill rot", "skill staleness", "outdated skill",
      "skill drift", "stale reference", "reference rot", "doc rot", "documentation drift",
      "bit rot", "knowledge rot"]),
    ("goal_revision", "目标变更层 (mid-flight goal revision / requirement change after work started)",
     ["goal revision", "requirement change", "mid-flight goal", "replanning trigger",
      "changed requirements", "scope revision", "goal change", "requirement drift",
      "plan revision", "goal mutation"]),
    ("interruption_cost", "中断代价层 (cost of interrupting an in-flight agent / context reconstruction)",
     ["interruption cost", "interrupt cost", "context reconstruction", "resume cost",
      "preemption cost", "interruptibility", "interruptible agent", "task switching cost",
      "handoff cost", "context rebuild"]),
    ("instruction_dilution", "指令稀释层 (instruction dilution / many-instruction interference)",
     ["instruction dilution", "instruction interference", "many-instruction",
      "constraint dilution", "instruction overload", "instruction crowding",
      "competing instructions", "instruction conflict"]),
    ("batch_approval", "批量批准层 (batch approval semantics / approve-many)",
     ["batch approval", "approve-many", "approve many", "bulk approval", "group approval",
      "batch consent", "multi-select approval"]),
    ("livelock", "活锁层 (livelock / no-progress detection distinct from deadlock)",
     ["livelock", "live lock", "no-progress", "no progress detection", "spin detection",
      "busy loop", "stuck detection"]),
    ("explore_exploit_agent", "智能体级探索-利用层 (agent-level explore/exploit, not bandit)",
     ["exploration exploitation tradeoff", "agent exploration", "explore exploit",
      "novelty search agent", "diversity of exploration", "premature convergence",
      "exploration collapse", "self-play diversity"]),
    ("reconciliation_loop", "对账循环层 (reconciliation loop / drift detection by re-reading truth)",
     ["reconciliation loop", "reconcile against", "periodic reconciliation",
      "state reconciliation", "desired vs actual state", "control loop drift"]),
    ("undo_semantics", "撤销语义层 (undo semantics of agent tool calls)",
     ["undo semantics", "semantic undo", "inverse action", "compensating transaction",
      "logical undo", "rollback of side effect", "effect reversal"]),
    ("context_loss", "上下文丢失层 (context loss / amnesia / lost session state)",
     ["context loss", "amnesia", "lost context", "session amnesia", "memory loss",
      "state loss", "forgotten context", "context dropout"]),
]


def load_queue_text():
    with open(QUEUE, encoding="utf-8", errors="replace") as f:
        raw = f.read()
    try:
        d = json.loads(raw, strict=False)
    except Exception:
        return raw
    parts = []
    for k in ("topics", "new_entries"):
        for t in d.get(k, []) or []:
            parts.append(t.get("topic", "") or "")
            parts.extend(t.get("new_findings", []) or [])
            for key in ("new_knowledge", "result"):
                if t.get(key):
                    parts.append(t[key])
    parts.append(d.get("note", "") or "")
    return "\n".join(parts)


VENDOR_MARKERS = ("red-teaming", "red-teaming/", "mukul975", "pharaoh-write", "godmode")


def load_skills_texts():
    texts, files, vendored = [], [], 0
    seen = set()
    for sd in SKILL_DIRS:
        for p in glob.glob(os.path.join(sd, "**", "SKILL.md"), recursive=True):
            rp = os.path.realpath(p)
            if rp in seen:
                continue
            seen.add(rp)
            try:
                t = open(p, encoding="utf-8", errors="replace").read()
            except Exception:
                continue
            files.append(p)
            low = p.lower()
            if any(m in low for m in VENDOR_MARKERS):
                vendored += 1
                continue
            texts.append(t)
    return texts, files, vendored


def hits(text, kws):
    """text: str or list[str]. Returns {keyword: total_count}."""
    if isinstance(text, (list, tuple)):
        low = "\n".join(text).lower()
    else:
        low = text.lower()
    out = {}
    for kw in kws:
        n = low.count(kw.lower())
        if n:
            out[kw] = n
    return out


def main():
    qtext = load_queue_text()
    stexts, files, vendored = load_skills_texts()
    print("queue chars=%d  skill files=%d  vendored_skipped=%d  non-vendored=%d"
          % (len(qtext), len(files), vendored, len(files) - vendored))
    print("skill docs chars=%d" % sum(len(t) for t in stexts))
    print()
    rows = []
    for pid, label, kws in PLANES:
        qh = hits(qtext, kws)
        dh = hits(stexts, kws)
        covered = bool(qh) or bool(dh)
        rows.append((pid, label, covered, qh, dh))
    rows.sort(key=lambda r: (r[2], r[0]))
    for pid, label, covered, qh, dh in rows:
        tag = "COVERED" if covered else "*** ZERO ***"
        print("%-12s %-24s %s" % (tag, pid, label[:60]))
        if covered:
            if qh:
                print("             queue: %s" % qh)
            if dh:
                dh2 = dict(sorted(dh.items(), key=lambda kv: -kv[1])[:5])
                print("             docs : %s" % dh2)
    print()
    print("ZERO planes:", [r[0] for r in rows if not r[2]])


if __name__ == "__main__":
    main()
