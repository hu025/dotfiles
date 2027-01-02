#!/usr/bin/env python3
"""mem_admission_audit.py — memory WRITE-ADMISSION audit (read-only).

Measures the gap between what Hermes' memory stores CONTAIN and what the
documented admission policy (agent/background_review.py::_MEMORY_ROUTING_BLOCK
+ _SKILL_EVIDENCE_BLOCK) says SHOULD be in them, plus the capacity pressure
those policies are supposed to prevent.

Policy axes recovered from Hermes source (NOT invented here):
  A1 routing    : one fact -> ONE store. USER.md = who the user is (persona,
                  preferences, communication/work style, personal details,
                  expectations about how you should behave).
                  MEMORY.md = facts about the ENVIRONMENT you operate in (tool
                  quirks, project conventions, config gotchas, paths, endpoints).
                  One fact to both stores bloats both until they hit their size
                  limits and crowds out the facts that matter (#30220).
  A2 grounding  : save only facts GROUNDED in this conversation; never infer the
                  user's traits, skill level, role, mood or preferences from
                  topic, tone or tools used; never turn a one-off request into a
                  standing preference (in either store) unless the user marked
                  it general ('always', 'from now on', 'remember') or stated a
                  standing like/dislike ('I hate X', 'stop doing Y').
  A3 standing   : a one-off becomes standing only with an explicit standing
                  marker.
  A4 evidence   : a skill/memory change needs evidence; work that simply went
                  well is not evidence.
  A5 capacity   : memory_char_limit / user_char_limit.
  A6 supersession-as-correction : Hermes HAS replace/patch/remove. But entries
                  accumulate *inline corrections* ("... 实测修正", "旧值 X，新值
                  Y") which keep the OLD fact alive in the same entry -> the
                  store grows monotonically even though the truth moved on.

Usage:
    python3 mem_admission_audit.py              # human-readable report
    python3 mem_admission_audit.py --json       # JSON block between markers

Env overrides (used by the negative-control suite):
    HERMES_AUDIT_MEM_DIR     dir holding MEMORY.md / USER.md
    HERMES_AUDIT_LIMIT_MEM   memory char limit
    HERMES_AUDIT_LIMIT_USR   user char limit

The auditor NEVER writes to the memories directory.
"""
import json, os, re, sys
from collections import Counter

HOME = os.path.expanduser("~")
MEM_DIR = os.environ.get("HERMES_AUDIT_MEM_DIR", os.path.join(HOME, ".hermes/memories"))
LIMIT_MEM = int(os.environ.get("HERMES_AUDIT_LIMIT_MEM", "18000"))
LIMIT_USR = int(os.environ.get("HERMES_AUDIT_LIMIT_USR", "6000"))
ENTRY_DELIMITER = "\n\u00a7\n"          # Hermes tools/memory_tool_store.py
STORES = {"MEMORY.md": LIMIT_MEM, "USER.md": LIMIT_USR}

# ---------------------------------------------------------------- policy regexes
# A1: the entry's SUBJECT is the user (belongs in USER.md), not the environment.
USER_SUBJECT = re.compile(
    r"(用户偏好|用户喜欢|用户讨厌|用户明确|用户要求|用户指定|用户说|用户QQ号|用户习惯|"
    r"对外口径|硬性边界|主人账号|"
    r"(?:^|\s)(?:用户|主人)\s*(?:偏好|喜欢|讨厌|明确|指定|要求|习惯|身份|是|希望|想要|说|用|QQ号|昵称|人格))")
# A3: one-off markers — a fact about THIS conversation, not a standing rule.
ONE_OFF = re.compile(r"(今天|本次|这次|刚才|临时|一次性|本轮|当下|此次|本次任务)")
# A3b: standing markers — the explicit opposite of one-off.
STANDING = re.compile(r"(永远|始终|一直|从现在起|以后都|默认必须|每次都|一律|默认是)")
# A6: inline supersession — the old fact is kept alive next to the new one.
CORRECTION = re.compile(
    r"(实测修正|已修正|已改为|更正|纠正|旧值|原为|此前是|已换成|不再|作废|已废|"
    r"superseded|已过时|已失效|改为|原来是|原版|早换了|复测)")
# A4: 'it worked' framing — a status report, not a rule.
WORKED = re.compile(r"(成功|正常|没问题|跑通|works|已修好|已修复|有效|通过|跑通)")
# Secret-shaped strings (Hermes masks credentials before showing them, but a
# raw credential in a stored entry would still be a finding).
SECRET = re.compile(
    r"(sk-[A-Za-z0-9_\-]{8,}|api[_-]?key\s*[:=]\s*\S+|password\s*[:=]\s*\S+|"
    r"Bearer\s+[A-Za-z0-9._\-]{10,})", re.I)


# ---------------------------------------------------------------------- helpers
def parse(path):
    """Mirror Hermes _parse_entries: split on the delimiter, strip, drop empties."""
    if not os.path.exists(path):
        return []
    raw = open(path, encoding="utf-8", errors="replace").read()
    return [p.strip() for p in raw.split(ENTRY_DELIMITER) if p.strip()]


def body(entry):
    """Strip a leading '## heading' line, keep the rest (Hermes' own layout)."""
    lines = entry.splitlines()
    if lines and lines[0].lstrip().startswith("##"):
        return "\n".join(lines[1:]).strip()
    return entry.strip()


def norm(s):
    return re.sub(r"[\s\u00a7]+", "", s).lower()


def grams(s, n=4):
    s = norm(s)
    if not s:
        return set()
    return {s[i:i + n] for i in range(max(1, len(s) - n + 1))}


def findings():
    stores = {fn: parse(os.path.join(MEM_DIR, fn)) for fn in STORES}

    out = {
        "memory_dir": MEM_DIR,
        "limits": dict(STORES),
        "capacity": {},
        "routing": {"misrouted_to_memory": [], "misrouted_to_memory_count": 0,
                    "misrouted_to_user": []},
        "duplication": {"exact_pairs": [], "near_pairs": []},
        "standing": {"one_off": [], "standing_marked": []},
        "correction": {"inline_corrections": []},
        "evidence": {"worked_framing": []},
        "secrets": [],
        "duplicate_headings": {},
    }

    # ---- A5 capacity (Hermes' own accounting: len(DELIM.join(entries)))
    for fn, ents in stores.items():
        n = len(ENTRY_DELIMITER.join(ents))
        lim = STORES[fn]
        p = os.path.join(MEM_DIR, fn)
        out["capacity"][fn] = {
            "entries": len(ents),
            "chars": n,
            "limit": lim,
            "usage_pct": round(n / lim * 100, 1) if lim else 0.0,
            "headroom": lim - n,
            "over_limit": n > lim,
            "file_bytes": os.path.getsize(p) if os.path.exists(p) else 0,
            "max_entry_chars": max((len(e) for e in ents), default=0),
        }

    mem, usr = stores["MEMORY.md"], stores["USER.md"]

    # ---- A1 routing: user-subject content in the environment store
    for i, e in enumerate(mem):
        b = body(e)
        if USER_SUBJECT.search(b):
            out["routing"]["misrouted_to_memory"].append({
                "store": "MEMORY.md", "index": i,
                "detail": b[:220], "rule": "A1-routing"})
    out["routing"]["misrouted_to_memory_count"] = len(out["routing"]["misrouted_to_memory"])

    ENV_SUBJECT = re.compile(r"(路径|端口|配置|脚本|端点|API|模型|登录态|cron|服务|目录|字段|参数|状态)")
    for j, e in enumerate(usr):
        b = body(e)
        if ENV_SUBJECT.search(b) and not USER_SUBJECT.search(b):
            out["routing"]["misrouted_to_user"].append({
                "store": "USER.md", "index": j,
                "detail": b[:220], "rule": "A1-routing"})

    # ---- A1 duplication across stores (the #30220 incident shape)
    mmap = {norm(body(e)): i for i, e in enumerate(mem)}
    umap = {norm(body(e)): j for j, e in enumerate(usr)}
    for k, i in mmap.items():
        if k and k in umap:
            out["duplication"]["exact_pairs"].append({
                "store": "MEMORY.md", "index": i, "other_index": umap[k],
                "detail": body(mem[i])[:220], "rule": "A1-duplication"})
    mg = [(i, grams(body(e))) for i, e in enumerate(mem)]
    ug = [(j, grams(body(e))) for j, e in enumerate(usr)]
    for i, g in mg:
        if not g:
            continue
        for j, h in ug:
            if not h:
                continue
            inter = len(g & h)
            if inter < 8:
                continue
            jac = inter / len(g | h)
            if jac >= 0.25:
                out["duplication"]["near_pairs"].append({
                    "store": "MEMORY.md", "index": i, "other_index": j,
                    "jaccard": round(jac, 3),
                    "detail": body(mem[i])[:220], "rule": "A1-duplication"})

    # ---- A3 standing
    for fn, ents in (("MEMORY.md", mem), ("USER.md", usr)):
        for i, e in enumerate(ents):
            b = body(e)
            if ONE_OFF.search(b) and not STANDING.search(b):
                out["standing"]["one_off"].append({
                    "store": fn, "index": i, "detail": b[:220], "rule": "A3-standing"})
            if STANDING.search(b):
                out["standing"]["standing_marked"].append({
                    "store": fn, "index": i, "detail": b[:220], "rule": "A3-standing"})

    # ---- A6 inline correction
    for fn, ents in (("MEMORY.md", mem), ("USER.md", usr)):
        for i, e in enumerate(ents):
            b = body(e)
            if CORRECTION.search(b):
                out["correction"]["inline_corrections"].append({
                    "store": fn, "index": i, "detail": b[:220], "rule": "A6-supersession"})

    # ---- A4 evidence framing
    for fn, ents in (("MEMORY.md", mem), ("USER.md", usr)):
        for i, e in enumerate(ents):
            b = body(e)
            if WORKED.search(b):
                out["evidence"]["worked_framing"].append({
                    "store": fn, "index": i, "detail": b[:220], "rule": "A4-evidence"})

    # ---- secrets
    for fn, ents in (("MEMORY.md", mem), ("USER.md", usr)):
        for i, e in enumerate(ents):
            if SECRET.search(e):
                out["secrets"].append({
                    "store": fn, "index": i, "detail": e[:220], "rule": "A8-secret"})

    # ---- A7 duplicate headings inside one store
    for fn, ents in (("MEMORY.md", mem), ("USER.md", usr)):
        keys = []
        for e in ents:
            for ln in e.splitlines():
                s = ln.strip()
                if s.startswith("##"):
                    keys.append(s)
        dup = {k: v for k, v in Counter(keys).items() if v > 1}
        out["duplicate_headings"][fn] = {
            "headings": len(keys), "unique": len(set(keys)),
            "duplicated": [{"key": k, "count": v} for k, v in dup.items()]}

    return out, stores


# ------------------------------------------------------------------- reporting
def report(r, stores):
    L = []
    A = L.append
    A("=" * 74)
    A("A5 CAPACITY  (Hermes' own accounting: len(DELIM.join(entries)))")
    A("=" * 74)
    for fn, c in r["capacity"].items():
        A(f"{fn}: entries={c['entries']:>3}  chars={c['chars']:>6}  limit={c['limit']:>6}  "
          f"usage={c['usage_pct']:5.1f}%  headroom={c['headroom']:>6}  "
          f"file_bytes={c['file_bytes']:>7}  max_entry={c['max_entry_chars']}")

    A("")
    A("=" * 74)
    A("A1 ROUTING — user-subject content in the ENVIRONMENT store")
    A("=" * 74)
    A(f"MEMORY.md entries whose subject is the USER: {r['routing']['misrouted_to_memory_count']}")
    for f in r["routing"]["misrouted_to_memory"]:
        A(f"   [{f['index']}] {f['detail'][:150]!r}")
    A(f"USER.md entries whose subject is the ENVIRONMENT: {len(r['routing']['misrouted_to_user'])}")
    for f in r["routing"]["misrouted_to_user"]:
        A(f"      [{f['index']}] {f['detail'][:140]!r}")

    A("")
    A("=" * 74)
    A("A1 DUPLICATION — same fact in both stores (#30220 incident shape)")
    A("=" * 74)
    A(f"exact pairs: {len(r['duplication']['exact_pairs'])}   "
      f"near pairs (4-gram jaccard>=0.25): {len(r['duplication']['near_pairs'])}")
    for f in r["duplication"]["exact_pairs"][:10]:
        A(f"   EXACT MEM[{f['index']}] == USR[{f['other_index']}]  {f['detail'][:80]!r}")
    for f in r["duplication"]["near_pairs"][:10]:
        A(f"   j={f['jaccard']:.2f} MEM[{f['index']}] || USR[{f['other_index']}]  {f['detail'][:80]!r}")

    A("")
    A("=" * 74)
    A("A3 STANDING — one-off facts stored without a standing marker")
    A("=" * 74)
    A(f"one-off entries: {len(r['standing']['one_off'])}   "
      f"explicitly standing: {len(r['standing']['standing_marked'])}")
    for f in r["standing"]["one_off"][:12]:
        A(f"   [{f['store']} {f['index']}] {f['detail'][:130]!r}")

    A("")
    A("=" * 74)
    A("A6 SUPERSESSION-AS-CORRECTION — the old fact stays alive next to the new one")
    A("=" * 74)
    A(f"entries carrying an inline correction: {len(r['correction']['inline_corrections'])}")
    for f in r["correction"]["inline_corrections"][:14]:
        A(f"   [{f['store']} {f['index']}] {f['detail'][:140]!r}")

    A("")
    A("=" * 74)
    A("A4 EVIDENCE — 'it worked' framing (status report, not a rule)")
    A("=" * 74)
    A(f"entries: {len(r['evidence']['worked_framing'])}")
    for f in r["evidence"]["worked_framing"][:10]:
        A(f"   [{f['store']} {f['index']}] {f['detail'][:130]!r}")

    A("")
    A("=" * 74)
    A("A7 DUPLICATE HEADINGS")
    A("=" * 74)
    for fn, d in r["duplicate_headings"].items():
        A(f"{fn}: headings={d['headings']} unique={d['unique']} duplicated={len(d['duplicated'])}")
        for x in d["duplicated"][:8]:
            A(f"    x{x['count']}  {x['key'][:80]!r}")

    A("")
    A("=" * 74)
    A("SECRETS")
    A("=" * 74)
    A(f"entries with credential-shaped strings: {len(r['secrets'])}")
    for f in r["secrets"][:6]:
        A(f"   [{f['store']} {f['index']}] {f['detail'][:130]!r}")
    A("")
    return "\n".join(L)


def main():
    r, stores = findings()
    if "--json" in sys.argv:
        print(report(r, stores))
        print("<<<JSON>>>")
        print(json.dumps(r, ensure_ascii=False, indent=2))
        print("<<<END>>>")
    else:
        print(report(r, stores))
    return 0


if __name__ == "__main__":
    sys.exit(main())
