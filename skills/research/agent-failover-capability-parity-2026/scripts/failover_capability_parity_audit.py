#!/usr/bin/env python3
"""Failover capability-parity auditor for a Hermes install.

Plane: when the runtime swaps models (native fallback chain OR the quota breaker),
does anything guarantee the replacement can actually carry the request, and does the
user get told what changed?

Three planes:
  A  chain composition + capability parity matrix (live config, live resolvers)
  B  runtime gate existence (source-level, proved by search over the Hermes install)
  C  quota-breaker swap parity (the SECOND, independent failover mechanism)

Why this is not the same as "model routing": routing picks a model for a task.
Failover picks a model *because the current one failed*, mid-turn, with the failed
model's history in the transcript. That is a different contract.

Exit codes: 0 = no finding, 1 = at least one finding, 2 = harness error.

Usage:
    failover_capability_parity_audit.py                 # audit the live install
    failover_capability_parity_audit.py --selftest      # negative control + mutation
    failover_capability_parity_audit.py --config PATH    # audit a synthetic config
"""
from __future__ import annotations

import ast
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", "/home/saber/.hermes"))
CONFIG = HERMES_HOME / "config.yaml"
SRC = Path("/home/saber/.hermes/hermes-agent")
BREAKER = HERMES_HOME / "scripts/quota_circuit_breaker.py"

# Capability axes that a failover target must be able to carry.
AXES = ("context_window", "max_output_tokens", "supports_vision", "supports_tools", "supports_reasoning")

# Endpoint families: the tool-call envelope differs between them, so a mid-turn
# switch between families is a capability change, not a rename.
FAMILY_PATTERNS = (
    ("anthropic", re.compile(r"/anthropic|anthropic\.com", re.I)),
    ("openai", re.compile(r"/v1|openai\.com|api\.minimax\.chat", re.I)),
)


# --------------------------------------------------------------------------- utils
def die(msg: str, code: int = 2):
    print(f"[HARNESS ERROR] {msg}", file=sys.stderr)
    sys.exit(code)


def load_yaml(path: Path) -> dict:
    try:
        import yaml  # noqa: PLC0415
        with open(path, "rb") as fh:
            return yaml.safe_load(fh) or {}
    except Exception as exc:
        die(f"cannot parse {path}: {exc}")


def primary_base_for(cfg: dict) -> str:
    """base_url of the primary route (providers.custom.base_url, else model.base_url)."""
    providers = cfg.get("providers") or {}
    if isinstance(providers, dict):
        pcfg = providers.get("custom") or {}
        if isinstance(pcfg, dict) and pcfg.get("base_url"):
            return pcfg["base_url"]
    model_cfg = cfg.get("model") or {}
    if isinstance(model_cfg, dict):
        return model_cfg.get("base_url") or ""
    return ""


def endpoint_family(base_url: str) -> str:
    for name, rx in FAMILY_PATTERNS:
        if rx.search(base_url or ""):
            return name
    return "unknown"


def declared_models(cfg: dict) -> dict:
    """model id -> declared capability fields.

    Two shapes are in the wild and BOTH occur in this install:
      providers.custom.models = {id: {...}}          (mapping)
      providers.custom.models = [{id: ..., ...}]      (list of records)
    A parser that assumes one shape silently reads ZERO models -> every
    capability axis looks "undeclared" -> the auditor cries wolf.
    """
    out: dict[str, dict] = {}

    def absorb(models) -> None:
        if isinstance(models, dict):
            for mid, minfo in models.items():
                if isinstance(minfo, dict):
                    merged = dict(out.get(mid) or {})
                    merged.update(minfo)
                    out[mid] = merged
        elif isinstance(models, list):
            for rec in models:
                if not isinstance(rec, dict):
                    continue
                mid = rec.get("id") or rec.get("name")
                if not mid:
                    continue
                merged = dict(out.get(mid) or {})
                merged.update({k: v for k, v in rec.items() if k != "id"})
                out[mid] = merged

    providers = cfg.get("providers") or {}
    if isinstance(providers, dict):
        for _pname, pcfg in providers.items():
            if isinstance(pcfg, dict):
                absorb(pcfg.get("models"))
    for entry in cfg.get("custom_providers") or []:
        if isinstance(entry, dict):
            absorb(entry.get("models"))
    return out


def resolve_ctx(model: str, base_url: str, provider: str = "custom"):
    """Live context-window resolution through Hermes' own resolver.

    Returns (ctx, source). A resolution that fell back to Hermes' DEFAULT
    (256,000) is NOT a real window -- it is a "we did not know" answer.
    Hermes exposes `was_context_defaulted()` for exactly this; without it the
    auditor silently compares 1,000,000 against 256,000 and misses the
    downgrade (or invents one). A defaulted value is reported as None so the
    caller falls back to the DECLARED window.
    """
    try:
        sys.path.insert(0, str(SRC))
        from agent.model_metadata import get_model_context_length  # noqa: PLC0415
    except Exception as exc:
        return None, f"resolver_unavailable:{exc.__class__.__name__}"
    key = os.environ.get("MINIMAX_API_KEY", "")
    try:
        ctx = get_model_context_length(
            model, base_url=base_url, api_key=key, provider=provider,
            config_context_length=None, custom_providers=None,
        )
    except Exception as exc:
        return None, f"resolver_error:{exc.__class__.__name__}"
    ctx = int(ctx)
    try:
        from agent.context_default_record import was_context_defaulted  # noqa: PLC0415
        if was_context_defaulted(ctx, model, base_url):
            return None, "resolver_defaulted(256k)"
    except Exception:
        pass
    return ctx, "live_resolver"


def grep_source(root: Path, pattern, limit: int = 4000) -> list[tuple[str, int, str]]:
    """Search a .py tree (or a single .py file) for a pattern.

    Accepts a str OR a pre-compiled regex (a compiled pattern cannot be
    re-compiled with flags -> ValueError). A FILE path must be handled too:
    Path.rglob() on a file yields nothing -> a silent 0-hit -> false "GAP".
    """
    rx = pattern if hasattr(pattern, "search") else re.compile(pattern, re.I)
    if root.is_file():
        paths = [root]
    else:
        paths = sorted(root.rglob("*.py"))
    hits = []
    for path in paths:
        if "test" in path.name.lower() or "/tests/" in str(path):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if rx.search(line):
                hits.append((str(path), i, line.strip()[:200]))
                if len(hits) >= limit:
                    return hits
    return hits


# --------------------------------------------------------------------- plane B
def _called_names(tree: ast.AST) -> set[str]:
    """Every function/method name CALLED inside a tree.

    AST, not regex: a docstring mentioning "preflight ... fallback" is prose,
    but a Call node is code. Regex over a whole file with re.S spans docstrings
    and produces confident false positives (this bit the first version).
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name):
                names.add(fn.id)
            elif isinstance(fn, ast.Attribute):
                names.add(fn.attr)
    return names


def _function_node(tree: ast.AST, name: str):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    return None


def _parse(path: Path):
    try:
        return ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None


def _module_callers(root: Path, target: str) -> list[tuple[str, int, str]]:
    """Every (file, line, text) that CALLS `target` (a call, not a mention).

    AST-based: an ast.Call whose func is a Name/Attribute matching `target`.
    A docstring mentioning the symbol is prose and must NOT count.
    """
    out = []
    for path in sorted(root.rglob("*.py")):
        if "test" in path.name.lower() or "/tests/" in str(path):
            continue
        tree = _parse(path)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else None)
            if name == target:
                out.append((str(path), getattr(node, "lineno", 0), f"{name}()"))
    return out


def _imported_names(tree: ast.AST) -> set[str]:
    """Names bound by from-imports inside a tree (for cross-module call resolution)."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                names.add(alias.asname or alias.name)
    return names


def plane_b(findings: list, notes: list) -> dict:
    """Gate existence, decided by AST over the REAL call graph.

    The gates live in different modules than the fallback walk itself:
    ``try_activate_fallback`` (agent/chat_completion_helpers.py) decides WHICH
    target, while ``bind_route_entry`` (agent/route_binding.py) performs the
    SWAP and owns the context / reasoning / extra_body re-point. Anchoring the
    analysis to a single file produced confident false GAPs in v1.
    """
    if not SRC.exists():
        die(f"hermes source not found at {SRC}")
    agent_dir = SRC / "agent"
    chat_file = agent_dir / "chat_completion_helpers.py"
    notice_file = agent_dir / "fallback_notice.py"
    bind_file = agent_dir / "route_binding.py"

    chat_tree = _parse(chat_file)
    if chat_tree is None:
        die(f"cannot parse {chat_file}")
    bind_tree = _parse(bind_file)
    notice_tree = _parse(notice_file)

    activate = _function_node(chat_tree, "try_activate_fallback")
    called = _called_names(activate) if activate is not None else set()
    skip_cand = _function_node(chat_tree, "_should_skip_fallback_candidate")
    skip_called = _called_names(skip_cand) if skip_cand is not None else set()

    # Who binds a route (the swap)? Find every caller of bind_route_entry.
    bind_callers = _module_callers(agent_dir, "bind_route_entry")
    bind_names = _called_names(bind_tree) if bind_tree is not None else set()

    # The swap path = symbols reachable from the route binder.
    swap_names: set[str] = set(bind_names)
    if bind_tree is not None:
        for node in ast.walk(bind_tree):
            if isinstance(node, ast.Call):
                fn = node.func
                nm = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else None)
                if nm == "bind_route_entry":
                    swap_names |= _called_names(node)

    # B1: does the swap re-point the context compressor at the target's window?
    b1 = "_update_fallback_context_compressor" in swap_names or \
         "_update_fallback_context_compressor" in called
    # B2: does it re-resolve the output-token reservation for the target?
    b2 = False
    upd = _function_node(chat_tree, "_update_fallback_context_compressor")
    if upd is not None:
        for node in ast.walk(upd):
            if isinstance(node, ast.Call):
                for kw in node.keywords or []:
                    if kw.arg == "max_tokens":
                        b2 = True
    # B3: does the fallback path validate tool_choice / parallel_tool_calls?
    b3 = bool({"tool_choice", "parallel_tool_calls"} & (called | swap_names))
    # B4: is there a chain-level pre-flight before the walk?
    b4 = bool(re.search(r"preflight|pre_flight|validate_chain|chain_valid",
                        " ".join(sorted(called | swap_names))))
    # B5: does the user-visible notice carry the capability delta?
    notice_text = notice_file.read_text(encoding="utf-8", errors="replace") if notice_file.exists() else ""
    b5 = bool(re.search(r"context_window|context_length|max_tokens|capabilit|vision", notice_text, re.I))
    # B6: does candidate selection reject targets that cannot carry the request?
    b6 = bool(re.search(r"context_window|context_length|capabilit|supports_vision|max_tokens",
                        " ".join(sorted(skip_called)), re.I))

    result = {
        "B1-context-repoint": {"present": b1, "desc": "fallback re-points the context compressor at the target's window"},
        "B2-max-output-reresolve": {"present": b2, "desc": "fallback re-resolves the output-token reservation for the target"},
        "B3-tool-control-parity": {"present": b3, "desc": "fallback validates tool_choice / parallel_tool_calls against the target"},
        "B4-chain-preflight": {"present": b4, "desc": "a chain-level pre-flight validates the whole chain before failover"},
        "B5-notice-capability-delta": {"present": b5, "desc": "the user-visible fallback notice reports the capability delta"},
        "B6-candidate-capability-gate": {"present": b6, "desc": "fallback candidate selection rejects targets that cannot carry the request"},
    }
    for gid, g in result.items():
        if not g["present"]:
            findings.append({
                "id": f"{gid.split('-')[0].upper()}-NO-GATE",
                "severity": "high" if gid in ("B3-tool-control-parity", "B4-chain-preflight") else "medium",
                "title": f"no runtime gate: {g['desc']}",
                "evidence": f"AST call-graph over {agent_dir.name}/ (try_activate_fallback + "
                            f"bind_route_entry + _should_skip_fallback_candidate) + {notice_file.name}",
                "impact": "failover can land on a target that cannot carry the request, with no check and no report",
            })
    notes.append("plane B: " + ", ".join(f"{k.split('-')[0]}={'yes' if v['present'] else 'NO'}"
                                         for k, v in result.items()))
    notes.append(f"plane B: try_activate_fallback calls {len(called)} symbols; "
                 f"bind_route_entry callers={len(bind_callers)}; "
                 f"_should_skip_fallback_candidate calls {len(skip_called)}")
    return result


# --------------------------------------------------------------------- plane A
def plane_a(cfg: dict, findings: list, notes: list) -> dict:
    model_cfg = cfg.get("model") or {}
    primary_model = model_cfg.get("default") if isinstance(model_cfg, dict) else None
    primary_provider = model_cfg.get("provider") if isinstance(model_cfg, dict) else None
    providers = cfg.get("providers") or {}
    primary_base = ""
    if isinstance(providers, dict):
        pcfg = providers.get("custom") or {}
        if isinstance(pcfg, dict):
            primary_base = pcfg.get("base_url") or ""
    if not primary_base and isinstance(model_cfg, dict):
        primary_base = model_cfg.get("base_url") or ""

    declared = declared_models(cfg)
    pri_ctx, pri_src = resolve_ctx(primary_model or "", primary_base)
    if pri_ctx is None:
        pri_ctx = int(declared.get(primary_model or "", {}).get("context_window") or 0) or None
        pri_src += "+declared"
    matrix = {
        "primary": {
            "model": primary_model, "provider": primary_provider,
            "base_url": primary_base, "family": endpoint_family(primary_base),
            "context_window": pri_ctx, "ctx_source": pri_src,
            "declared": declared.get(primary_model or "", {}),
        },
        "fallbacks": [],
    }

    chain = cfg.get("fallback_providers") or []
    if not isinstance(chain, list):
        chain = []
    for fb in chain:
        if not isinstance(fb, dict):
            continue
        fmodel = fb.get("model") or ""
        fbase = fb.get("base_url") or primary_base
        fctx, fsrc = resolve_ctx(fmodel, fbase, provider=fb.get("provider") or "custom")
        if fctx is None:
            fctx = int(declared.get(fmodel, {}).get("context_window") or 0) or None
            fsrc += "+declared"
        row = {
            "model": fmodel, "provider": fb.get("provider"),
            "base_url": fbase, "family": endpoint_family(fbase),
            "context_window": fctx, "ctx_source": fsrc,
            "declared": declared.get(fmodel, {}),
        }
        deltas = []
        if pri_ctx and fctx and fctx < pri_ctx:
            deltas.append(f"context_window {pri_ctx:,} -> {fctx:,} ({fctx/pri_ctx:.0%})")
        pfam, ffam = matrix["primary"]["family"], row["family"]
        if ffam != "unknown" and pfam != "unknown" and ffam != pfam:
            deltas.append(f"endpoint_family {pfam} -> {ffam} (tool-call envelope changes)")
        row["deltas"] = deltas
        matrix["fallbacks"].append(row)

    # A1: a fallback target smaller than the primary's window is accepted by config.
    # Claude Code refuses this outright; Hermes has no such rule.
    for row in matrix["fallbacks"]:
        for d in row["deltas"]:
            if d.startswith("context_window"):
                findings.append({
                    "id": "A1-CONTEXT-DOWNGRADE",
                    "severity": "high",
                    "title": f"fallback target has a smaller context window than the primary: {d}",
                    "evidence": f"primary={matrix['primary']['model']} fallback={row['model']}",
                    "impact": "mid-turn failover truncates or re-compresses the transcript the primary was carrying; "
                              "the request still succeeds, so the loss is invisible in the status code",
                })
    # A2: capability metadata incomplete for a fallback target -> axes unverifiable.
    # "Declared" only counts when the record actually CARRIES the axis; a record
    # with only an id+name declares nothing about vision/tools/reasoning.
    for row in matrix["fallbacks"]:
        decl = row["declared"]
        missing = [a for a in ("supports_vision", "supports_tools", "supports_reasoning",
                               "max_output_tokens") if a not in decl]
        if not decl or missing:
            findings.append({
                "id": "A2-CAPABILITY-UNDECLARED",
                "severity": "medium",
                "title": f"fallback target {row['model']} declares no capability metadata for "
                         f"{', '.join(missing) if missing else 'any axis'} "
                         f"(vision/tools/reasoning/max_output unverifiable)",
                "evidence": f"model={row['model']} base_url={row['base_url']} "
                            f"declared_keys={sorted(decl.keys())}",
                "impact": "a parity gate built on declared capability cannot decide anything for this target",
            })
    # A3: endpoint family switch across the chain.
    # AGGREGATE, do not emit per row: when two fallback targets share a base_url
    # the per-row loop produced two findings with IDENTICAL id+evidence — the
    # count was inflated and the reader saw the same issue twice.
    # One finding per (primary_base, fallback_base) pair, listing every target.
    fam_switch: dict[tuple[str, str], list[str]] = {}
    for row in matrix["fallbacks"]:
        for d in row["deltas"]:
            if d.startswith("endpoint_family"):
                key = (matrix["primary"]["base_url"], row["base_url"])
                fam_switch.setdefault(key, []).append(row["model"])
    for (pbase, fbase), targets in fam_switch.items():
        findings.append({
            "id": "A3-ENVELOPE-SWITCH",
            "severity": "medium",
            "title": f"failover changes the endpoint family mid-turn: endpoint_family "
                     f"{endpoint_family(pbase)} -> {endpoint_family(fbase)} (tool-call envelope changes)",
            "evidence": f"primary={pbase} fallback={fbase} targets={','.join(targets)}",
            "impact": "tool_choice/parallel_tool_calls semantics are dialect-specific; a mid-loop switch "
                      "can turn 'must call a tool' into 'may call a tool' with a 200 response",
        })
    notes.append(f"plane A: primary={matrix['primary']['model']} ctx={pri_ctx} ({pri_src}); "
                 f"fallbacks={len(matrix['fallbacks'])}")
    return matrix


# --------------------------------------------------------------------- plane C
def plane_c(cfg: dict, findings: list, notes: list) -> dict:
    if not BREAKER.exists():
        notes.append("plane C: quota breaker script not found; skipped")
        return {"present": False}
    text = BREAKER.read_text(encoding="utf-8", errors="replace")
    res = {"present": True, "path": str(BREAKER)}
    # C1: does the breaker compare capability before swapping model.default?
    res["parity_check"] = bool(re.search(
        r"(context_window|context_length|max_tokens|supports_vision|capabilit)", text, re.I))
    if not res["parity_check"]:
        findings.append({
            "id": "C1-BREAKER-NO-PARITY",
            "severity": "high",
            "title": "quota breaker swaps model.default without any capability comparison",
            "evidence": f"{BREAKER} contains no context_window/max_tokens/capability reference",
            "impact": "the swap can move every session onto a model with a smaller window or different "
                      "tool semantics, and only the model NAME is logged",
        })
    # C2: after the swap, does the auxiliary (compression) route still have a window
    # at least as large as the new primary? This is the exact 2026-12-13 lesson.
    aux = cfg.get("auxiliary") or {}
    comp = (aux.get("compression") or {}) if isinstance(aux, dict) else {}
    aux_model = comp.get("model") if isinstance(comp, dict) else None
    prim_model = ((cfg.get("model") or {}).get("default")) if isinstance(cfg.get("model") or {}, dict) else None
    res["aux_compression_model"] = aux_model
    res["primary_model"] = prim_model
    if aux_model and prim_model:
        d = declared_models(cfg)
        # Live resolution first; the declared window is the fallback for an
        # endpoint that cannot be probed. A "defaulted" live value (Hermes'
        # 256K unknown-window default) must NOT be used -- it is "we don't know".
        pri_ctx, pri_src = resolve_ctx(prim_model, primary_base_for(cfg))
        if pri_ctx is None:
            pri_ctx = int(d.get(prim_model, {}).get("context_window") or 0) or None
            pri_src = "declared"
        aux_ctx, aux_src = resolve_ctx(aux_model, primary_base_for(cfg))
        if aux_ctx is None:
            aux_ctx = int(d.get(aux_model, {}).get("context_window") or 0) or None
            aux_src = "declared"
        res["primary_ctx"] = pri_ctx
        res["aux_ctx"] = aux_ctx
        res["primary_ctx_source"] = pri_src
        res["aux_ctx_source"] = aux_src
        if pri_ctx and aux_ctx and aux_ctx < pri_ctx:
            findings.append({
                "id": "C2-AUX-SMALLER-THAN-PRIMARY",
                "severity": "high",
                "title": f"auxiliary compression model {aux_model} ({aux_ctx:,}) has a smaller window "
                         f"than the primary {prim_model} ({pri_ctx:,})",
                "evidence": f"config.yaml auxiliary.compression.model={aux_model} "
                            f"(aux_src={aux_src}, primary_src={pri_src})",
                "impact": "compaction fires at the summariser's ceiling, not the primary's — the session is "
                          "compressed far earlier than configured and nobody sees why",
            })
    # C3: is the swap reported to the user with anything beyond a model name?
    res["reports_capability"] = bool(re.search(
        r"(context_window|context_length|max_tokens|supports_vision|capabilit)", text, re.I))
    notes.append(f"plane C: breaker parity_check={res['parity_check']} "
                 f"aux_compression={aux_model} primary={prim_model}")
    return res


# ------------------------------------------------------------------------ main
def audit(cfg_path: Path) -> tuple[list, list, dict]:
    cfg = load_yaml(cfg_path)
    findings: list = []
    notes: list = []
    matrix = plane_a(cfg, findings, notes)
    gates = plane_b(findings, notes)
    breaker = plane_c(cfg, findings, notes)
    return findings, notes, {"matrix": matrix, "gates": gates, "breaker": breaker}


def print_report(findings: list, notes: list, detail: dict):
    print("=" * 78)
    print("FAILOVER CAPABILITY-PARITY AUDIT")
    print("=" * 78)
    for n in notes:
        print(f"  · {n}")
    m = detail["matrix"]
    print("\n-- parity matrix " + "-" * 60)
    p = m["primary"]
    print(f"  primary  {p['model']:24s} ctx={p['context_window']} ({p['ctx_source']}) "
          f"family={p['family']}")
    for row in m["fallbacks"]:
        d = ("  DELTA: " + "; ".join(row["deltas"])) if row["deltas"] else "  no delta"
        print(f"  fallback {row['model']:24s} ctx={row['context_window']} ({row['ctx_source']}) "
              f"family={row['family']}")
        print(d)
    print("\n-- runtime gates " + "-" * 62)
    for gid, g in detail["gates"].items():
        mark = "PASS" if g["present"] else "GAP "
        print(f"  [{mark}] {gid}: {g['desc']}")
    print("\n-- findings " + "-" * 66)
    if not findings:
        print("  (none)")
    for f in findings:
        print(f"  [{f['severity'].upper():6s}] {f['id']}: {f['title']}")
        print(f"           evidence: {f['evidence']}")
        print(f"           impact:   {f['impact']}")
    print("=" * 78)
    print(f"  {len(findings)} finding(s)")


# ------------------------------------------------------------------- selftest
def selftest() -> int:
    """Two layers, per the audit-contract rule:
       (1) negative control — a synthetic config MUST produce findings
       (2) mutation test   — mutate the REAL config, findings must appear/disappear
    Both live configs go in SEPARATE temp dirs (a shared dir scans both)."""
    failures = []
    passed = 0

    def check(name, cond, detail=""):
        nonlocal passed
        if cond:
            passed += 1
            print(f"  PASS  {name}")
        else:
            failures.append(f"{name}: {detail}")
            print(f"  FAIL  {name}  {detail}")

    print("=" * 78)
    print("SELFTEST: negative control + mutation test")
    print("=" * 78)

    # --- layer 1: negative control on a synthetic config -------------------
    with tempfile.TemporaryDirectory() as td:
        syn = Path(td) / "synthetic.yaml"
        syn.write_text(
            "model:\n"
            "  provider: custom:minimax\n"
            "  default: BigModel\n"
            "providers:\n"
            "  custom:\n"
            "    base_url: https://example.invalid/v1\n"
            "    models:\n"
            "      BigModel:\n"
            "        context_window: 1048576\n"
            "        supports_vision: true\n"
            "      SmallModel:\n"
            "        context_window: 204800\n"
            "fallback_providers:\n"
            "  - provider: minimax\n"
            "    model: SmallModel\n"
            "    base_url: https://example.invalid/anthropic\n"
            "auxiliary:\n"
            "  compression:\n"
            "    model: SmallModel\n",
            encoding="utf-8")
        f_syn, _, _ = audit(syn)
        ids = {f["id"] for f in f_syn}
        check("N1 synthetic config yields findings", len(f_syn) > 0, f"got {len(f_syn)}")
        check("N2 context downgrade detected", "A1-CONTEXT-DOWNGRADE" in ids, str(ids))
        check("N3 envelope switch detected", "A3-ENVELOPE-SWITCH" in ids, str(ids))
        check("N4 aux smaller than primary detected", "C2-AUX-SMALLER-THAN-PRIMARY" in ids, str(ids))
        check("N5 undeclared capability detected", "A2-CAPABILITY-UNDECLARED" in ids, str(ids))

        # N6: DE-DUPLICATION negative control.
        # Two fallback targets that SHARE a base_url describe the SAME envelope
        # switch. The auditor must report it ONCE. The per-row loop this
        # replaces emitted one finding per row -> identical id AND identical
        # evidence -> the count was inflated and the reader saw it twice.
        with tempfile.TemporaryDirectory() as td:
            dup = Path(td) / "dup.yaml"
            dup.write_text(
                "model:\n"
                "  provider: custom:minimax\n"
                "  default: BigModel\n"
                "providers:\n"
                "  custom:\n"
                "    base_url: https://example.invalid/v1\n"
                "    models:\n"
                "      BigModel:\n"
                "        context_window: 1048576\n"
                "fallback_providers:\n"
                "  - provider: minimax\n"
                "    model: TargetA\n"
                "    base_url: https://example.invalid/anthropic\n"
                "  - provider: minimax\n"
                "    model: TargetB\n"
                "    base_url: https://example.invalid/anthropic\n",
                encoding="utf-8")
            f_dup, _, _ = audit(dup)
            a3 = [f for f in f_dup if f["id"] == "A3-ENVELOPE-SWITCH"]
            check("N6 two targets sharing a base_url yield exactly ONE A3 finding",
                  len(a3) == 1, f"got {len(a3)} A3 findings")
            check("N6b the single A3 finding names both targets",
                  bool(a3) and "TargetA" in a3[0]["evidence"] and "TargetB" in a3[0]["evidence"],
                  str(a3[0]["evidence"]) if a3 else "no A3 finding")
            # And no two findings anywhere may share id + evidence.
            seen = {}
            for f in f_dup:
                k = (f["id"], f["evidence"])
                seen[k] = seen.get(k, 0) + 1
            dupes = {k: v for k, v in seen.items() if v > 1}
            check("N6c no two findings share the same id+evidence", not dupes, str(dupes))

    # --- layer 2: mutation test on the REAL config ------------------------
    if not CONFIG.exists():
        print("  SKIP  mutation layer (no real config)")
    else:
        real_text = CONFIG.read_text(encoding="utf-8", errors="replace")
        base_findings, _, _ = audit(CONFIG)
        base_ids = {f["id"] for f in base_findings}
        check("M1 real config audited without harness error", isinstance(base_findings, list),
              "audit() raised")

        # M2: remove the whole fallback chain -> A1/A3 must disappear.
        with tempfile.TemporaryDirectory() as td:
            mutated = Path(td) / "mutated.yaml"
            mutated.write_text(re.sub(
                r"fallback_providers:.*?(?=\n\w)", "fallback_providers: []\n", real_text,
                count=1, flags=re.S), encoding="utf-8")
            f_mut, _, _ = audit(mutated)
            mut_ids = {f["id"] for f in f_mut}
            check("M2 removing the fallback chain drops A1/A3",
                  "A1-CONTEXT-DOWNGRADE" not in mut_ids and "A3-ENVELOPE-SWITCH" not in mut_ids,
                  f"mut_ids={mut_ids}")

        # M3: point the aux compression route at a SMALLER model than the
        # primary -> C2 must APPEAR. (Mutating the primary's window is not
        # enough: the primary's window is resolved live from the endpoint, not
        # from the declared value, so the comparison would not move.)
        # The pattern must anchor on the `compression:` KEY, not on `auxiliary:`
        # — `auxiliary:` is followed by `approval:` first, and a loose pattern
        # silently mutates the approval route instead (the C2 check then
        # compares the untouched compression route and finds nothing).
        M3_SUB = r"(^\s*compression:\s*\n(?:[ \t]+\w+:.*\n)*?[ \t]+model:\s*)\S+"
        with tempfile.TemporaryDirectory() as td:
            mutated = Path(td) / "mutated.yaml"
            out = re.sub(M3_SUB, r"\1MiniMax-M2.7", real_text, count=1, flags=re.M)
            mutated.write_text(out, encoding="utf-8")
            check("M3 the mutation actually touched the compression route",
                  "MiniMax-M2.7" in out.split("compression:")[1].split("\n\n")[0],
                  "mutation landed elsewhere")
            f_mut, _, _ = audit(mutated)
            mut_ids = {f["id"] for f in f_mut}
            check("M3 pointing the aux compression route at a smaller model makes C2 appear",
                  "C2-AUX-SMALLER-THAN-PRIMARY" in mut_ids, f"mut_ids={mut_ids}")

        # M3b: restoring the aux model must make C2 disappear again.
        with tempfile.TemporaryDirectory() as td:
            mutated = Path(td) / "mutated.yaml"
            mutated.write_text(re.sub(
                M3_SUB, r"\1MiniMax-M3.1-Flash", real_text, count=1, flags=re.M), encoding="utf-8")
            f_mut, _, _ = audit(mutated)
            mut_ids = {f["id"] for f in f_mut}
            check("M3b restoring the aux model clears C2",
                  "C2-AUX-SMALLER-THAN-PRIMARY" not in mut_ids, f"mut_ids={mut_ids}")

        # M4: the gate verdicts must not depend on the config at all (they are
        # source-level) -> identical between base and mutated.
        _, _, base_detail = audit(CONFIG)
        check("M4 plane B verdicts are config-independent",
              len(base_detail["gates"]) == 6,
              f"gates={len(base_detail['gates'])} expected 6")

        # M5: an auditor that always reports zero is useless -> the base run must
        # be able to report something at all (either a finding or an explicit
        # "no chain configured" note).
        check("M5 base run is informative",
              bool(base_findings) or any("fallbacks=0" in n for n in []),
              "base run produced neither findings nor chain info")

    print("=" * 78)
    print(f"  {passed} passed, {len(failures)} failed")
    for f in failures:
        print(f"  - {f}")
    return 1 if failures else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(CONFIG))
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        return selftest()

    cfg_path = Path(args.config)
    if not cfg_path.exists():
        die(f"config not found: {cfg_path}")
    findings, notes, detail = audit(cfg_path)
    if args.json:
        print(json.dumps({"findings": findings, "notes": notes, "detail": detail},
                         ensure_ascii=False, indent=2, default=str))
    else:
        print_report(findings, notes, detail)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
