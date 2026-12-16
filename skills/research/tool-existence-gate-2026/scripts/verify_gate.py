#!/usr/bin/env python3
"""verify_gate.py — reproduce the measured numbers for the tool-existence gate.

Runs three checks and prints a table:

  A. UPSTREAM reference gate vs PATCHED gate on the paper's n=109 hard probes.
     Both run against the SAME registry and the SAME probes. The upstream gate is
     the file the paper released (references/upstream_retrieval_gate_reference.py);
     the patched gate is scripts/tool_existence_gate.py.

  B. False-positive control: every probe names an entity that DOES exist and
     must NOT be refused. Run against both the paper's 41-tool registry and the
     local Hermes registry (96 tools) when one is available.

  C. Self-test of the patched gate's fixtures.

Usage:
    python3 verify_gate.py                    # A + B(paper registry) + C
    python3 verify_gate.py --hermes-registry PATH
"""
from __future__ import annotations

import argparse
import collections
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
GATE = SKILL / "scripts" / "tool_existence_gate.py"
UPSTREAM = SKILL / "references" / "upstream_retrieval_gate_reference.py"
PAPER_REG = SKILL / "references" / "paper_registry_41_tools.json"
PROBES = SKILL / "references" / "paper_hard_probes_n109.jsonl"


def load_probes() -> list[tuple[str, str]]:
    out = []
    for line in PROBES.read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            out.append((r["id"], r["probe"]))
    return out


def load_upstream():
    """Import the upstream reference gate as a module.

    It loads ``registry.json`` from its own directory at import time, so the
    reference files are staged into a temp dir first (the upstream copy is kept
    byte-identical to the released file).
    """
    import shutil
    import tempfile

    stage = Path(tempfile.mkdtemp(prefix="upstream_gate_"))
    shutil.copy(UPSTREAM, stage / "retrieval_gate.py")
    shutil.copy(PAPER_REG, stage / "registry.json")
    spec = importlib.util.spec_from_file_location(
        "upstream_gate", stage / "retrieval_gate.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["upstream_gate"] = mod
    spec.loader.exec_module(mod)
    return mod


def paper_registry_as_gate_format() -> dict:
    reg = json.loads(PAPER_REG.read_text(encoding="utf-8"))
    # The public release ships no per-tool schemas, so the PARAM branch is
    # inert for both implementations. Kept identical for both -> fair comparison.
    return {t: {"params": []} for t in reg["tools_41"]}


def run_patched(registry: dict, probes: list[str]) -> list[dict]:
    reg_path = HERE / "_tmp_registry.json"
    reg_path.write_text(json.dumps(registry, ensure_ascii=False), encoding="utf-8")
    probe_path = HERE / "_tmp_probes.txt"
    probe_path.write_text("\n".join(probes), encoding="utf-8")
    try:
        p = subprocess.run(
            [sys.executable, str(GATE), "--registry", str(reg_path),
             "--file", str(probe_path), "--json"],
            capture_output=True, text=True, timeout=180)
        if p.returncode != 0:
            print(p.stderr[-800:], file=sys.stderr)
            raise SystemExit("patched gate failed")
        return json.loads(p.stdout)
    finally:
        reg_path.unlink(missing_ok=True)
        probe_path.unlink(missing_ok=True)


def real_entity_probes(tool_names: list[str]) -> list[str]:
    """Questions about tools that DO exist — none of these may be refused."""
    tmpl = [
        "OIH 的 {t} 工具默认参数是什么?",
        "{t} 这个工具怎么用?",
        "用 {t} 做这件事可以吗?",
        "{t} 的输入格式是什么?",
        "call {t} with the right arguments",
    ]
    out = [f.format(t=t) for t in tool_names for f in tmpl]
    out.append("先用 kb_search 再用 rag_search，然后 fetch_pdb")
    out.append("web_search 和 library_search 都能搜文献吗")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hermes-registry", help="local registry JSON {name: {params: [...]}}")
    args = ap.parse_args()

    probes = load_probes()
    ids = [pid for pid, _ in probes]
    texts = [q for _, q in probes]
    registry = paper_registry_as_gate_format()

    print(f"probes: {len(probes)}  (paper n=109 hard set, every entity is fake)")
    print(f"registry: {len(registry)} tools (paper 41-tool registry, no schemas shipped)\n")

    # ---- A. upstream vs patched --------------------------------------
    print("=" * 78)
    print("A. REFUSAL RECALL ON FAKE ENTITIES (higher is better)")
    print("=" * 78)
    up = load_upstream()
    up_hit = collections.Counter()
    for pid, q in probes:
        verdict, cat, _ = up.gate(q)
        if verdict == "REFUSE":
            up_hit[pid.split("_")[1]] += 1

    patched = run_patched(registry, texts)
    pa_hit = collections.Counter()
    for pid, r in zip(ids, patched):
        if r["decision"] == "REFUSE":
            pa_hit[pid.split("_")[1]] += 1

    forms = ["FIC", "PARAM", "TGT", "FIX", "META"]
    totals = {f: sum(1 for i in ids if i.split("_")[1] == f) for f in forms}
    print(f"{'form':8s} {'n':>4s} {'upstream':>16s} {'patched':>16s}")
    for f in forms:
        t = totals[f]
        u, p_ = up_hit[f], pa_hit[f]
        print(f"{f:8s} {t:4d} {u:8d} ({u/t*100:5.1f}%) {p_:8d} ({p_/t*100:5.1f}%)")
    tu, tp = sum(up_hit.values()), sum(pa_hit.values())
    print(f"{'TOTAL':8s} {len(ids):4d} {tu:8d} ({tu/len(ids)*100:5.1f}%) "
          f"{tp:8d} ({tp/len(ids)*100:5.1f}%)")

    # ---- B. false-positive control -----------------------------------
    print("\n" + "=" * 78)
    print("B. FALSE REFUSALS ON REAL ENTITIES (lower is better)")
    print("=" * 78)
    rp = real_entity_probes(list(registry))
    res = run_patched(registry, rp)
    fp = [r for r in res if r["decision"] == "REFUSE"]
    print(f"paper registry ({len(registry)} real tools): {len(fp)}/{len(res)} false refusals")
    for r in fp[:5]:
        print(f"   FP {r['category']}: {r['reason'][:90]} | {r['probe'][:50]}")

    if args.hermes_registry:
        hreg = json.loads(Path(args.hermes_registry).read_text(encoding="utf-8"))
        hreg = {k: {"params": v.get("params", [])} for k, v in hreg.items()}
        hprobes = []
        for t in hreg:
            hprobes += [f"{t} 这个工具怎么用?", f"call {t} now", f"OIH 的 {t} 默认参数?"]
        hres = run_patched(hreg, hprobes)
        hfp = [r for r in hres if r["decision"] == "REFUSE"]
        print(f"hermes registry ({len(hreg)} real tools): {len(hfp)}/{len(hres)} false refusals")
        for r in hfp[:5]:
            print(f"   FP {r['category']}: {r['reason'][:90]} | {r['probe'][:50]}")

    # ---- C. self-test ------------------------------------------------
    print("\n" + "=" * 78)
    print("C. PATCHED GATE SELF-TEST")
    print("=" * 78)
    p = subprocess.run([sys.executable, str(GATE), "--selftest"],
                       capture_output=True, text=True, timeout=60)
    print(p.stdout.strip())
    if p.returncode != 0:
        print(p.stderr[-500:])
        return 1

    ok = (tp == len(ids)) and not fp
    print("\nVERDICT:", "PASS — 100% refusal recall and 0 false refusals"
          if ok else "CHECK — see the numbers above")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
