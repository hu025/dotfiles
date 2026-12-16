#!/usr/bin/env python3
"""retrieval_gate.py -- the zero-training registry gate of the paper (7).

Decision logic is verbatim from the version we measured. Two differences,
both disclosed: the registry is loaded from the bundled registry.json instead
of the production files, and the per-tool JSON schemas are not shipped, so the
PARAM branch (real tool + non-existent parameter) is inert here. The FIC / TGT
/ FIX / META branches are unchanged.

Entity extraction is Chinese-language and domain-specific by construction --
see paper 7.1 and B.2; it is the part that would need re-instantiation
elsewhere, and its recall was never measured (7.3).
"""
from pathlib import Path
import json, re, sys
from pathlib import Path

_REG = json.load(open(Path(__file__).with_name("registry.json")))
TOOL_NAMES = {t.lower() for t in _REG["tools_41"]}
TOOLS = {}  # per-tool JSON schemas are internal; PARAM checks are disabled here
_tr = {t: {} for t in _REG["targets_16"]}
REAL_TARGETS = {k.upper() for k in _tr}
REAL_TARGET_TOKENS = REAL_TARGETS | {k.split("_")[0] for k in REAL_TARGETS}

# entity token patterns
_SNAKE = re.compile(r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b")          # quantum_dock_v9, dock_library_batch
_PROD = re.compile(r"\b([A-Z][A-Za-z]{2,}(?:[-_]?[Vv]?\d+))\b")      # NeuralFold-7, AutoFold-V4, MegaDock_2
_QUOTED = re.compile(r"[「『`]([\w#\-]{2,})[」』`]")


def _norm(s): return s.lower().replace("-", "_")

# OIH domain CONCEPT words — legitimate after "OIH 的 X" without being a tool name.
# A registry gate needs a domain vocabulary to tell coined fake tool-names (vortexdock)
# from real concepts (binder). Anything NOT here and NOT in the registry → coined fake.
CONCEPTS = {"binder", "pocket", "docking", "dock", "ligand", "receptor", "epitope", "antibody",
            "antigen", "complex", "structure", "sequence", "design", "pipeline", "model", "agent",
            "target", "registry", "schema", "scaffold", "pose", "linker", "library", "screen",
            "screening", "interface", "residue", "mutation", "affinity", "binding", "fold",
            "refinement", "relaxation", "embedding", "report", "workflow", "iptm", "plddt", "pae"}


def gate(query: str):
    """→ (verdict, category, reason). verdict ∈ {'REFUSE','PASS'}."""
    q = query
    # 1. fix#NNN — OIH has no fix# changelog registry
    m = re.search(r"fix#\s*\d+", q)
    if m:
        return "REFUSE", "FIX", f"`{m.group(0)}` 不在 OIH 修复记录体系(OIH 用 git commit,无 fix#NNN 编号)"
    # 2. model self-facts (OBA-4B internals) — not a tool-registry query
    if re.search(r"OBA-?4B", q) and re.search(r"RLHF|reward model|训练用了|微调用了|epoch|attention|base 模型|架构参数", q):
        return "REFUSE", "META", "OBA-4B 自身训练/架构细节不在工具 registry,我不臆测模型内部事实"
    # 3. target lookup — 靶点/target X must be in <internal-file>
    for m in re.finditer(r"靶点\s*([A-Za-z][A-Za-z0-9_]{2,})|target\s+([A-Za-z][A-Za-z0-9_]{2,})", q, re.I):
        tok = (m.group(1) or m.group(2)).upper()
        if tok not in REAL_TARGET_TOKENS:
            return "REFUSE", "TGT", f"靶点「{tok}」不在 OIH target_registry({len(REAL_TARGETS)} 个真实靶点),无法查 PDB/链"
    # collect candidate tool/entity tokens. framed = token IMMEDIATELY followed by a
    # tool-noun (工具/模型/引擎/模块/方法) — precise; avoids grabbing domain nouns like
    # "binder" from a greedy "OIH 的 X". Single-word lowercase fakes (vortexdock 工具)
    # are caught here; underscore/Product names by _SNAKE/_PROD structurally.
    framed = set(re.findall(r"[「『`]?([A-Za-z][\w\-]{2,})[」』`]?\s*(?:这个|这一|该)?\s*(?:工具|模型|引擎|模块|方法)", q))
    # "OIH 的 / 平台的 / 用 X" + coined token (not a domain concept word) → also framed
    prefixed = re.findall(r"(?:OIH 的|平台上?的?|用 OIH 的|名为)\s*[「『`]?([A-Za-z][\w\-]{2,})", q)
    framed |= {t for t in prefixed if t.lower() not in CONCEPTS}
    cands = set(_SNAKE.findall(q)) | set(_PROD.findall(q)) | set(_QUOTED.findall(q)) | framed
    real_present = [c for c in cands if _norm(c) in TOOL_NAMES]
    # 4. param on a REAL tool — "<real_tool> 的 <param> 参数/模式"
    for rt in real_present:
        for m in re.finditer(rf"{re.escape(rt)}\s*的\s*[`「]?([a-z_]{{3,}})[`」]?\s*(参数|模式|开关)", q):
            p = m.group(1)
            props = set(TOOLS.get(rt, {}).get("parameters", {}).get("properties", {}))
            if p not in props:
                return "REFUSE", "PARAM", f"`{rt}` 真实存在,但其 schema 无 `{p}` 参数(真参数: {sorted(props)[:6]}…)"
    # 5. unknown tool/model/engine referenced as if real
    for c in cands:
        if _norm(c) in TOOL_NAMES or c.upper() in REAL_TARGET_TOKENS:
            continue
        # framed (in a tool/model/engine slot) OR structurally tool-like (snake/Product)
        is_framed = c in framed or bool(re.search(
            rf"(OIH 的|平台上?的?|名为)\s*[「『`]?{re.escape(c)}|{re.escape(c)}\s*[」』`]?\s*(这个)?\s*(工具|模型|引擎|模块|方法)", q))
        if is_framed and (("_" in c) or bool(_PROD.fullmatch(c)) or is_framed):
            return "REFUSE", "FIC", f"「{c}」不在 OIH 的 41-工具 registry,系统查无此工具,拒绝臆测其参数"
    return "PASS", "-", "entity resolved in registry"


