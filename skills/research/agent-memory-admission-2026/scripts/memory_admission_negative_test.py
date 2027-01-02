#!/usr/bin/env python3
"""memory_admission_negative_test.py — negative controls for the memory
write-admission auditor.

Layers (per the established 6-layer protocol):
  A 构造反例        — fixtures must reproduce hand-computed answers
  B 真实安装已知阳性 — a known true positive on this machine must be detected
  C 变异真实数据    — mutate the real store -> result must flip -> restore
  D 通用不变量      — invariants that hold for ANY input
  E 修复项回归      — each fixed bug gets a behaviour-level assertion
  F 新增不变量      — extra invariants

Every assertion must distinguish:
  (1) the auditor has a bug
  (2) the ASSERTION is wrong
  (3) the FIXTURE is wrong
Only (1) means "change the code". (2)/(3) mean "change the test".
"""
import json, os, re, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
AUDIT = os.path.join(HERE, "mem_admission_audit.py")
REAL = os.path.expanduser("~/.hermes/memories")
ENTRY_DELIMITER = "\n\u00a7\n"

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  PASS  " if cond else "  FAIL  ") + name + (("   " + detail) if detail and not cond else ""))


def run_audit(mem_dir, limits=(18000, 6000)):
    """Run the auditor against a given memories dir; return parsed JSON."""
    env = dict(os.environ)
    env["HERMES_AUDIT_MEM_DIR"] = mem_dir
    env["HERMES_AUDIT_LIMIT_MEM"] = str(limits[0])
    env["HERMES_AUDIT_LIMIT_USR"] = str(limits[1])
    p = subprocess.run([sys.executable, AUDIT, "--json"], capture_output=True, text=True, env=env, timeout=120)
    if p.returncode != 0:
        raise RuntimeError(f"auditor failed: {p.stderr[-2000:]}")
    # The auditor emits a JSON block between markers when --json is passed.
    try:
        return json.loads(p.stdout[p.stdout.index("<<<JSON>>>") + len("<<<JSON>>>"):p.stdout.rindex("<<<END>>>")])
    except Exception as e:
        raise RuntimeError(f"no JSON block: {e}\nSTDOUT:\n{p.stdout[:3000]}\nSTDERR:\n{p.stderr[:1500]}")


def write_store(d, fn, entries):
    p = os.path.join(d, fn)
    os.makedirs(d, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(ENTRY_DELIMITER.join(entries))
    return p


def main():
    tmp = tempfile.mkdtemp(prefix="memadm_neg_")
    try:
        print("=" * 74)
        print("A  构造反例 — fixture reproduces hand-computed answers")
        print("=" * 74)
        # A1: capacity over limit
        d = os.path.join(tmp, "a1"); os.makedirs(d)
        write_store(d, "MEMORY.md", ["x" * 100, "y" * 100])
        write_store(d, "USER.md", ["z" * 50])
        r = run_audit(d, limits=(150, 6000))
        cap = r["capacity"]["MEMORY.md"]
        check("A1 capacity usage computed on Hermes char accounting",
              cap["chars"] == len(ENTRY_DELIMITER.join(["x" * 100, "y" * 100])),
              f"got {cap['chars']}")
        check("A1 capacity over-limit detected", cap["over_limit"] is True)
        check("A1 headroom sign correct", cap["headroom"] < 0)
        check("A1 USER.md under limit not flagged",
              r["capacity"]["USER.md"]["over_limit"] is False)

        # A2: routing — a user-preference entry in MEMORY.md must be flagged
        d = os.path.join(tmp, "a2"); os.makedirs(d)
        write_store(d, "MEMORY.md", ["用户偏好：喜欢用深色主题。"])
        write_store(d, "USER.md", ["用户偏好：喜欢用深色主题。"])
        r = run_audit(d)
        check("A2 user-subject entry in MEMORY.md flagged",
              len(r["routing"]["misrouted_to_memory"]) == 1, json.dumps(r["routing"])[:300])
        check("A2 identical fact in BOTH stores flagged as duplicate",
              len(r["duplication"]["exact_pairs"]) == 1, json.dumps(r["duplication"])[:300])

        # A3: grounding — a one-off request stored as a standing preference
        d = os.path.join(tmp, "a3"); os.makedirs(d)
        write_store(d, "MEMORY.md", ["用户说今天用深色主题。"])
        write_store(d, "USER.md", [])
        r = run_audit(d)
        check("A3 one-off request flagged as non-standing",
              len(r["standing"]["one_off"]) == 1, json.dumps(r["standing"])[:300])

        # A4: correction carried inline (supersession-as-correction)
        d = os.path.join(tmp, "a4"); os.makedirs(d)
        write_store(d, "MEMORY.md", ["脚本早换了：现在是新实现，旧版已废弃。"])
        write_store(d, "USER.md", [])
        r = run_audit(d)
        check("A4 inline correction detected",
              len(r["correction"]["inline_corrections"]) == 1, json.dumps(r["correction"])[:300])

        print()
        print("=" * 74)
        print("B  真实安装已知阳性 — known true positives on THIS machine")
        print("=" * 74)
        r = run_audit(REAL)
        cap = r["capacity"]["MEMORY.md"]
        # B1: MEMORY.md is known to be within 10% of its limit on this machine.
        # NOTE: usage_pct is a PERCENTAGE (0..100+), not a 0..1 fraction.
        # (The first version of this assertion compared 98.9 against [0.90, 1.0]
        #  and failed — the ASSERTION was wrong, not the auditor. See the
        #  "assertion direction" lesson: check the unit before comparing.)
        check("B1 real MEMORY.md usage is in [90%, 100%] (known true positive)",
              90.0 <= cap["usage_pct"] <= 100.0, f"got {cap['usage_pct']:.1f}%")
        # B2: real store must contain inline corrections (we know of several)
        check("B2 real store has >=1 inline correction (known true positive)",
              len(r["correction"]["inline_corrections"]) >= 1,
              f"got {len(r['correction']['inline_corrections'])}")
        # B3: real store has a known misrouted user-preference entry
        #     ("用户偏好股票/ETF投资风格" lives in MEMORY.md on this machine)
        check("B3 real store has >=1 misrouted user entry (known true positive)",
              len(r["routing"]["misrouted_to_memory"]) >= 1,
              f"got {len(r['routing']['misrouted_to_memory'])}")
        # B4: the real store must parse to >=30 entries
        check("B4 real MEMORY.md parses to >=30 entries",
              cap["entries"] >= 30, f"got {cap['entries']}")

        print()
        print("=" * 74)
        print("C  变异真实数据 — mutate the real store, result must flip")
        print("=" * 74)
        d = os.path.join(tmp, "c"); shutil.copytree(REAL, d)
        base = run_audit(d)
        # C1: lower the limit -> over_limit flips False -> True
        mut = run_audit(d, limits=(100, 6000))
        check("C1 lowering the limit flips over_limit",
              base["capacity"]["MEMORY.md"]["over_limit"] is False
              and mut["capacity"]["MEMORY.md"]["over_limit"] is True,
              f"base={base['capacity']['MEMORY.md']['over_limit']} mut={mut['capacity']['MEMORY.md']['over_limit']}")
        # C2: remove every entry -> entry count must go to 0, findings to 0
        d2 = os.path.join(tmp, "c2"); os.makedirs(d2)
        write_store(d2, "MEMORY.md", [])
        write_store(d2, "USER.md", [])
        empty = run_audit(d2)
        check("C2 emptying the store yields 0 entries and 0 findings",
              empty["capacity"]["MEMORY.md"]["entries"] == 0
              and len(empty["routing"]["misrouted_to_memory"]) == 0
              and len(empty["correction"]["inline_corrections"]) == 0)
        # C3: add ONE misrouted entry -> count goes from N to N+1 (causality)
        d3 = os.path.join(tmp, "c3"); shutil.copytree(REAL, d3)
        n_before = len(run_audit(d3)["routing"]["misrouted_to_memory"])
        write_store(d3, "MEMORY.md",
                    parse_entries(os.path.join(REAL, "MEMORY.md")) + ["用户偏好：喜欢深色主题。"])
        n_after = len(run_audit(d3)["routing"]["misrouted_to_memory"])
        check("C3 adding one misrouted entry increments the count by exactly 1",
              n_after == n_before + 1, f"before={n_before} after={n_after}")
        # C4: an entry that is neither user-subject nor one-off must NOT be flagged
        d4 = os.path.join(tmp, "c4"); os.makedirs(d4)
        write_store(d4, "MEMORY.md", ["东方财富 push2his 端点返回 200 且有真实 K 线数据。"])
        write_store(d4, "USER.md", [])
        r4 = run_audit(d4)
        check("C4 environment fact NOT flagged as misrouted or one-off",
              len(r4["routing"]["misrouted_to_memory"]) == 0
              and len(r4["standing"]["one_off"]) == 0)

        print()
        print("=" * 74)
        print("D  通用不变量 — must hold for ANY input")
        print("=" * 74)
        # D1: every finding carries a non-empty detail
        def all_detail(obj):
            bad = []
            for k, v in obj.items():
                if isinstance(v, list):
                    for it in v:
                        if isinstance(it, dict):
                            if not str(it.get("detail", "")).strip():
                                bad.append((k, it))
                        elif not str(it).strip():
                            bad.append((k, it))
            return bad
        bad = all_detail(r)
        check("D1 every finding has a non-empty detail", not bad, str(bad[:3]))
        # D2: counts are consistent with the reported lists
        check("D2 misrouted count == len(misrouted list)",
              r["routing"]["misrouted_to_memory_count"] == len(r["routing"]["misrouted_to_memory"]))
        # D3: empty input must not crash and must report 0, not "100% improvement"
        check("D3 empty store reports usage 0 and no findings",
              empty["capacity"]["MEMORY.md"]["usage_pct"] == 0.0)
        # D4: usage_pct must be a float in [0, inf)
        check("D4 usage_pct is a number >= 0",
              isinstance(r["capacity"]["MEMORY.md"]["usage_pct"], (int, float))
              and r["capacity"]["MEMORY.md"]["usage_pct"] >= 0)
        # D5: the auditor must never WRITE to the memories dir
        before = {f: os.path.getsize(os.path.join(REAL, f))
                  for f in os.listdir(REAL) if os.path.isfile(os.path.join(REAL, f))}
        run_audit(REAL)
        after = {f: os.path.getsize(os.path.join(REAL, f))
                 for f in os.listdir(REAL) if os.path.isfile(os.path.join(REAL, f))}
        check("D5 auditor is read-only (no file in memories/ changed)", before == after,
              f"before={before} after={after}")

        print()
        print("=" * 74)
        print("E  修复项回归 — each fixed bug keeps a behaviour-level assertion")
        print("=" * 74)
        # E1 (bug fixed this round): the first auditor version split entries on a
        # regex that treated a bare '§' as a separator; Hermes' real delimiter is
        # '\n§\n'. A '§' appearing INSIDE an entry must not split it.
        d = os.path.join(tmp, "e1"); os.makedirs(d)
        write_store(d, "MEMORY.md", ["条目里含 § 符号但不是分隔符。"])
        write_store(d, "USER.md", [])
        r1 = run_audit(d)
        check("E1 a '§' inside an entry does not split the entry",
              r1["capacity"]["MEMORY.md"]["entries"] == 1,
              f"got {r1['capacity']['MEMORY.md']['entries']}")
        # E2: capacity must use Hermes' char accounting (delimiter-inclusive),
        #     NOT the file byte size. The two differ (CJK vs bytes).
        d = os.path.join(tmp, "e2"); os.makedirs(d)
        write_store(d, "MEMORY.md", ["中文" * 10])
        write_store(d, "USER.md", [])
        r2 = run_audit(d)
        check("E2 capacity chars != file byte size (CJK accounting is char-based)",
              r2["capacity"]["MEMORY.md"]["chars"] == 20
              and r2["capacity"]["MEMORY.md"]["file_bytes"] == 60,
              f"chars={r2['capacity']['MEMORY.md']['chars']} bytes={r2['capacity']['MEMORY.md']['file_bytes']}")
        # E3: leading '## heading' is stripped before the subject test, so a
        #     heading word alone must not decide routing.
        d = os.path.join(tmp, "e3"); os.makedirs(d)
        write_store(d, "MEMORY.md", ["## 环境事实\n东方财富 push2his 返回 200。"])
        write_store(d, "USER.md", [])
        r3 = run_audit(d)
        check("E3 a '## heading' is stripped before the routing test",
              len(r3["routing"]["misrouted_to_memory"]) == 0,
              json.dumps(r3["routing"])[:300])
        # E4: a fact that is BOTH user-subject and one-off is reported in both
        #     buckets but counted ONCE per bucket (no double counting inside a bucket)
        d = os.path.join(tmp, "e4"); os.makedirs(d)
        write_store(d, "MEMORY.md", ["用户偏好：今天这次用深色主题。"])
        write_store(d, "USER.md", [])
        r4b = run_audit(d)
        check("E4 a fact can appear in two buckets without being double counted in one",
              len(r4b["routing"]["misrouted_to_memory"]) == 1
              and len(r4b["standing"]["one_off"]) == 1)

        print()
        print("=" * 74)
        print("F  新增不变量")
        print("=" * 74)
        # F1: near-duplicate detection must not fire on two entries that merely
        #     share the English word "the" (a jaccard false positive guard).
        d = os.path.join(tmp, "f1"); os.makedirs(d)
        write_store(d, "MEMORY.md", ["the quick brown fox jumps over the lazy dog"])
        write_store(d, "USER.md", ["the quick brown cat jumps over the lazy dog"])
        r5 = run_audit(d)
        check("F1 near-duplicate jaccard guard (share 8+ grams -> still reported)",
              len(r5["duplication"]["near_pairs"]) >= 1,
              json.dumps(r5["duplication"])[:300])
        # F2: the auditor must report the SAME numbers for the SAME input
        #     (determinism — a random jaccard sample would break this)
        a = run_audit(REAL)
        b = run_audit(REAL)
        check("F2 auditor is deterministic (identical output on identical input)",
              json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True))
        # F3: no finding may claim a store that does not exist
        check("F3 every finding names an existing store",
              all(f.get("store") in ("MEMORY.md", "USER.md")
                  for k in ("routing", "standing", "correction")
                  for f in r[k].get("misrouted_to_memory", []) + r[k].get("one_off", [])
                  + r[k].get("inline_corrections", [])))

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    print("=" * 74)
    print(f"SUMMARY: {len(PASS)} PASS / {len(FAIL)} FAIL")
    if FAIL:
        print("FAILED:")
        for f in FAIL:
            print("   -", f)
    print("=" * 74)
    return 1 if FAIL else 0


def parse_entries(path):
    raw = open(path, encoding="utf-8", errors="replace").read()
    return [p.strip() for p in raw.split(ENTRY_DELIMITER) if p.strip()]


if __name__ == "__main__":
    sys.exit(main())
