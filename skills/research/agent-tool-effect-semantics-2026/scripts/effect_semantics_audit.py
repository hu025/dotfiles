#!/usr/bin/env python3
"""Audit MCP tool annotations against the external-effect anomaly catalog.

Backed by:
  - Trofimov & Novikov, "When Tool Calls Succeed but Workflows Fail:
    Anomalies at the Agent-Tool Boundary" (arXiv:2609.15397)
  - Mohammadi et al., "Atomix: Timely, Transactional Tool Use for Reliable
    Agentic Workflows" (arXiv:2602.14849)

The catalog's Table 4 asks: for each of the eight external-effect anomalies,
can the shared tool interface express the capability needed to exclude it?
The paper's answer, measured over 98,291 tools in the official MCP registry,
is "no" for every capability except a coarse idempotence hint.

This script applies the same test to *this* machine's MCP inventory so the
answer is local, reproducible, and re-runnable when servers change. It reads
annotations only -- it never calls a tool.

Usage:
    python3 effect_semantics_audit.py                # use Hermes config
    python3 effect_semantics_audit.py --config PATH   # explicit config path
    python3 effect_semantics_audit.py --json          # machine-readable
    python3 effect_semantics_audit.py --sample N      # tools to probe (default 40)

Exit codes:
    0 = audit completed (regardless of findings)
    2 = could not read config or probe any server
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from typing import Any

# --- The anomaly catalog (arXiv:2609.15397 Table 2 + Table 4) -----------------

ANOMALIES = {
    "A1": {
        "name": "Duplicated",
        "family": "uncertainty",
        "capability": "authoritative convergence on one outcome",
        "mcp_expressible": False,
        "nearest_hint": "idempotentHint",
        "note": "idempotentHint marks the property but supplies no idempotency key",
    },
    "A2": {
        "name": "Missing",
        "family": "uncertainty",
        "capability": "authoritative outcome; atomic multi-effect participation",
        "mcp_expressible": False,
        "nearest_hint": None,
        "note": "no status endpoint, no prepare/commit",
    },
    "A3": {
        "name": "Orphaned",
        "family": "uncertainty",
        "capability": "outcome resolution before compensating",
        "mcp_expressible": False,
        "nearest_hint": None,
        "note": "no outcome query, no outcome-conditioned compensation",
    },
    "A4": {
        "name": "Residue",
        "family": "workflow",
        "capability": "residue prevention or safe neutralization",
        "mcp_expressible": False,
        "nearest_hint": None,
        "note": "no compensation declaration, no staging",
    },
    "A5": {
        "name": "Premature",
        "family": "workflow",
        "capability": "pre-externalization observation or control",
        "mcp_expressible": False,
        "nearest_hint": None,
        "note": "no quote/dry_run, no hold with expiry",
    },
    "A6": {
        "name": "Contaminated",
        "family": "workflow",
        "capability": "dependency observability; commit control",
        "mcp_expressible": False,
        "nearest_hint": None,
        "note": "no stable effect/resource identity, no dependency tracking",
    },
    "A7": {
        "name": "Conflicting",
        "family": "interaction",
        "capability": "shared-resource coordination",
        "mcp_expressible": False,
        "nearest_hint": "openWorldHint",
        "note": "openWorldHint only says the domain is open, it does not scope the resource",
    },
    "A8": {
        "name": "Phantom",
        "family": "interaction",
        "capability": "control of external observability",
        "mcp_expressible": False,
        "nearest_hint": None,
        "note": "no visibility control; an exogenous reaction cannot be compensated",
    },
}

HINT_FIELDS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")

# --- Config reading -----------------------------------------------------------


def _read_yaml(path: str) -> dict:
    try:
        import yaml
    except ImportError:
        raise SystemExit("PyYAML not available; cannot read Hermes config")
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def discover_servers(config_path: str) -> list[tuple[str, str, list[str]]]:
    """Return [(name, url, args)] for remote HTTP MCP servers in the config."""
    cfg = _read_yaml(config_path)
    raw = cfg.get("mcp_servers") or {}
    if not isinstance(raw, dict):
        return []
    out: list[tuple[str, str, list[str]]] = []
    for name, spec in raw.items():
        if not isinstance(spec, dict):
            continue
        if spec.get("disabled") or spec.get("enabled") is False:
            continue
        url = spec.get("url")
        if url:
            out.append((name, url, []))
    return out


# --- Probing ------------------------------------------------------------------


async def _probe_http(url: str, limit: int) -> tuple[list[dict], str | None]:
    """Call tools/list on a streamable-HTTP MCP server. Returns (tools, error)."""
    try:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
    except ImportError as exc:
        return [], f"mcp client unavailable: {exc}"

    # mcp 2.x yields a 2-tuple TransportStreams; 1.x yielded a 3-tuple.
    # Detect at runtime rather than pinning a version.
    try:
        async with streamable_http_client(url) as streams:
            read, write = streams[0], streams[1]
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.list_tools()
    except Exception as exc:  # noqa: BLE001 - audit must survive any server error
        return [], f"{type(exc).__name__}: {exc}"

    tools: list[dict] = []
    for tool in getattr(result, "tools", [])[:limit]:
        ann = getattr(tool, "annotations", None)
        if ann is None:
            hints: dict[str, bool] = {}
        elif isinstance(ann, dict):
            hints = {k: v for k, v in ann.items() if k in HINT_FIELDS and isinstance(v, bool)}
        else:
            hints = {}
            for camel, snake in (
                ("readOnlyHint", "read_only_hint"),
                ("destructiveHint", "destructive_hint"),
                ("idempotentHint", "idempotent_hint"),
                ("openWorldHint", "open_world_hint"),
            ):
                val = getattr(ann, camel, getattr(ann, snake, None))
                if isinstance(val, bool):
                    hints[camel] = val
        tools.append({"name": getattr(tool, "name", "?"), "hints": hints})
    return tools, None


# --- Analysis -----------------------------------------------------------------


def classify(tool: dict) -> str:
    """Assign the txunwind/Atomix four-tier effect class from declared hints.

    read_only      -> readOnlyHint true
    reversible     -> destructive false, idempotent true   (additive + retryable)
    compensatable  -> destructive true, idempotent true     (destructive but repeatable)
    irreversible   -> destructive true, idempotent false    (destructive + not repeatable)

    Only `readOnlyHint` is an explicit signal. destructiveHint/idempotentHint
    are advisory booleans with defaults (true/false), so "not declared" and
    "declared false" must stay distinguishable -- that distinction is the whole
    point of the audit.
    """
    h = tool.get("hints") or {}
    if h.get("readOnlyHint") is True:
        return "read_only"
    destructive = h.get("destructiveHint")
    idempotent = h.get("idempotentHint")
    if destructive is True and idempotent is not True:
        return "irreversible"
    if destructive is True and idempotent is True:
        return "compensatable"
    if destructive is False:
        return "reversible"
    return "unclassified"


def analyse(tools: list[dict]) -> dict:
    total = len(tools)
    any_hint = sum(1 for t in tools if t.get("hints"))
    all_four = sum(1 for t in tools if len(t.get("hints") or {}) == 4)
    # destructiveHint is only meaningful when readOnlyHint is false
    destructive_applicable = sum(
        1 for t in tools
        if (t.get("hints") or {}).get("destructiveHint") is not None
        and (t.get("hints") or {}).get("readOnlyHint") is not True
    )
    destructive_true = sum(
        1 for t in tools
        if (t.get("hints") or {}).get("destructiveHint") is True
        and (t.get("hints") or {}).get("readOnlyHint") is not True
    )
    tiers: dict[str, int] = {}
    for t in tools:
        tiers[classify(t)] = tiers.get(classify(t), 0) + 1
    return {
        "total_tools": total,
        "tools_with_any_hint": any_hint,
        "tools_with_all_four_hints": all_four,
        "destructive_hint_applicable": destructive_applicable,
        "destructive_hint_true": destructive_true,
        "effect_tiers": tiers,
        "expressible_capabilities": 0,
        "total_capabilities": len(ANOMALIES),
    }


def build_report(per_server: list[dict]) -> dict:
    all_tools = [t for s in per_server for t in s["tools"]]
    summary = analyse(all_tools)
    return {
        "catalog": "arXiv:2609.15397 external-effect anomaly catalog (A1-A8)",
        "servers": per_server,
        "summary": summary,
        "anomalies": ANOMALIES,
    }


def render(report: dict) -> str:
    out: list[str] = []
    s = report["summary"]
    out.append("MCP tool-effect semantics audit")
    out.append(f"  catalog: {report['catalog']}")
    out.append("")
    out.append("Inventory")
    for srv in report["servers"]:
        if srv["error"]:
            out.append(f"  {srv['name']:<18} ERROR {srv['error']}")
            continue
        st = srv["summary"]
        out.append(
            f"  {srv['name']:<18} {st['total_tools']:>4} tools | "
            f"any-hint {st['tools_with_any_hint']:>4} | all-4 {st['tools_with_all_four_hints']:>4} | "
            f"destructive-applicable {st['destructive_hint_applicable']:>4} | "
            f"destructive=true {st['destructive_hint_true']:>4}"
        )
        out.append(f"  {'':<18} effect tiers: {st['effect_tiers']}")
    out.append("")
    out.append("Boundary capability expressibility (Table 4 of the paper)")
    for key, meta in ANOMALIES.items():
        nearest = meta["nearest_hint"] or "-"
        out.append(
            f"  {key} {meta['name']:<14} expressible: NO   "
            f"nearest hint: {nearest:<18} ({meta['note']})"
        )
    out.append("")
    out.append(
        f"  capabilities fully expressible: {s['expressible_capabilities']}/{s['total_capabilities']}"
    )
    out.append("")
    out.append("Reading: no MCP annotation can exclude any of A1-A8 in general.")
    out.append("The runtime must supply the semantics out of band (adapter-declared")
    out.append("idempotency keys, registered inverses, per-effect tiers) or accept")
    out.append("the anomalies. See references/ for what each anomaly costs in practice.")
    return "\n".join(out)


async def run(config_path: str, sample: int) -> dict:
    servers = discover_servers(config_path)
    if not servers:
        raise SystemExit(f"no remote MCP servers found in {config_path}")
    per_server: list[dict] = []
    for name, url, _ in servers:
        tools, err = await _probe_http(url, sample)
        entry: dict[str, Any] = {"name": name, "url": url, "tools": tools, "error": err}
        entry["summary"] = analyse(tools) if tools else {
            "total_tools": 0, "tools_with_any_hint": 0, "tools_with_all_four_hints": 0,
            "destructive_hint_applicable": 0, "destructive_hint_true": 0,
            "effect_tiers": {}, "expressible_capabilities": 0,
            "total_capabilities": len(ANOMALIES),
        }
        per_server.append(entry)
    return build_report(per_server)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=os.path.expanduser("~/.hermes/config.yaml"))
    ap.add_argument("--json", action="store_true", help="emit JSON instead of text")
    ap.add_argument("--sample", type=int, default=40, help="tools to probe per server")
    args = ap.parse_args()

    if not os.path.exists(args.config):
        print(f"config not found: {args.config}", file=sys.stderr)
        return 2

    try:
        report = asyncio.run(run(args.config, args.sample))
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"audit failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(render(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
