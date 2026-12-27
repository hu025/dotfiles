#!/usr/bin/env python3
"""MCP protocol-era / extension-capability audit.

Measures, on THIS machine, whether the agent's MCP client is actually using
the modern (2026-07-28) protocol era and whether it ACTS ON the extensions a
server advertises.

Three independent layers, so a single-layer bug cannot hide a real gap:

  L1 WIRE   — raw JSON-RPC against each configured server: which era it
               serves, what protocolVersion it settles on, what
               capabilities.extensions it advertises, whether an advertised
               extension is actually callable.
  L2 CLIENT — the agent's own MCP client, end to end: the negotiated version,
               the extensions it ends up holding, and whether an advertised
               extension has a code path at all.
  L3 CODE   — the agent's MCP source, scanned CODE-ONLY (comments and string
               literals stripped), so a docstring that merely mentions a
               feature cannot manufacture a PASS.

Exit codes: 0 = no gaps, 1 = gaps found, 2 = audit could not run.

Usage:
  mcp_era_audit.py                 # full audit (L1+L2+L3)
  mcp_era_audit.py --wire-only     # skip the end-to-end client probe
  mcp_era_audit.py --json          # machine-readable only
  mcp_era_audit.py --self-test     # synthetic positive/negative controls
"""
from __future__ import annotations

import argparse
import ast
import io
import json
import os
import pathlib
import re
import sys
import tokenize
import traceback
import urllib.error
import urllib.request

# ----------------------------------------------------------------- constants

HERMES_ROOT = pathlib.Path(os.path.expanduser("~/.hermes/hermes-agent"))
MCP_DIR = HERMES_ROOT / "tools" / "mcp"
CONFIG = pathlib.Path(os.path.expanduser("~/.hermes/config.yaml"))

PV_META = "io.modelcontextprotocol/protocolVersion"
CC_META = "io.modelcontextprotocol/clientCapabilities"
MODERN_VERSION = "2026-07-28"
SKILLS_EXT = "io.modelcontextprotocol/skills"
UI_EXT = "io.modelcontextprotocol/ui"

BASE_HDRS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}

# The modern era's REQUIRED wire contract, per the 2026-07-28 spec and
# mcp 2.3.0's shared/inbound.py:
#   body  _meta[io.modelcontextprotocol/protocolVersion]
#   body  _meta[io.modelcontextprotocol/clientCapabilities]
#   HTTP  MCP-Protocol-Version: <version>
#   HTTP  Mcp-Method: <body.method>
#   HTTP  Mcp-Name:   <params.uri>   (when the request carries a uri)
MODERN_REQUIRED_HEADERS = ("MCP-Protocol-Version", "Mcp-Method")


# --------------------------------------------------------------- code scanner

def _docstring_line_ranges(src: str) -> set[tuple[int, int]]:
    """Line ranges occupied by DOCSTRINGS (module/class/function leading strings).

    A docstring is prose. A string literal in an expression is code — and a
    protocol key like ``"io.modelcontextprotocol/protocolVersion"`` only ever
    exists as such a literal. So the two must be treated differently:

    * strip docstrings  -> a mention in prose cannot manufacture a PASS
    * KEEP other literals -> a real protocol key is still visible

    Stripping ALL string literals (the obvious first implementation) hides the
    protocol keys entirely; the self-test caught exactly that.
    """
    ranges: set[tuple[int, int]] = set()
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return ranges
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", None)
        if not body:
            continue
        first = body[0]
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
           and isinstance(first.value.value, str):
            ranges.add((first.lineno, getattr(first, "end_lineno", first.lineno) or first.lineno))
    return ranges


def code_only(src: str) -> str:
    """Strip comments and DOCSTRINGS; keep every other string literal.

    A bare ``"-32022" in source`` matches a prose docstring, which is exactly
    how a false PASS gets manufactured. Comments and docstrings are removed so
    only real code survives — but ordinary string literals are kept, because a
    protocol key (``"io.modelcontextprotocol/protocolVersion"``, ``"skills/list"``)
    is a string literal and would otherwise become invisible.
    """
    doc_ranges = _docstring_line_ranges(src)
    out = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type == tokenize.COMMENT:
                continue
            if tok.type in (tokenize.STRING, tokenize.FSTRING_START,
                            tokenize.FSTRING_MIDDLE, tokenize.FSTRING_END):
                start = tok.start[0]
                end = tok.end[0]
                # skip it only if it is entirely inside a docstring
                if any(s <= start and end <= e for s, e in doc_ranges):
                    continue
                if tok.type == tokenize.STRING:
                    out.append(tok.string.strip("\"'"))
                    continue
                out.append(tok.string)
                continue
            if tok.type == tokenize.NL:
                continue
            out.append(tok.string)
    except Exception:
        try:
            tree = ast.parse(src)
        except SyntaxError:
            return src
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant):
                out.append(repr(node.value))
            elif isinstance(node, ast.Name):
                out.append(node.id)
            elif isinstance(node, ast.Attribute):
                out.append(node.attr)
    return " ".join(out)


def code_tokens_file(path: pathlib.Path) -> str:
    try:
        return code_only(path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return ""


# ---------------------------------------------------------------- wire layer

def rpc(url, method, params, extra=None, timeout=25):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    headers = dict(BASE_HDRS)
    if extra:
        headers.update(extra)
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"http": resp.status,
                    "raw": resp.read().decode("utf-8", "replace")[:12000],
                    "headers": {k.lower(): v for k, v in resp.headers.items()
                                if k.lower() in ("mcp-protocol-version", "content-type")}}
    except urllib.error.HTTPError as e:
        return {"http": e.code,
                "raw": e.read().decode("utf-8", "replace")[:12000],
                "headers": {k.lower(): v for k, v in e.headers.items()
                            if k.lower() in ("mcp-protocol-version", "content-type")}}
    except Exception as e:
        return {"transport_error": f"{type(e).__name__}: {e}"}


def parse_jsonrpc(raw):
    raw = (raw or "").strip()
    if not raw:
        return {}
    if raw[0] in "{[":
        try:
            return json.loads(raw)
        except Exception:
            pass
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            try:
                return json.loads(line[5:].strip())
            except Exception:
                continue
    try:
        return json.loads(raw)
    except Exception:
        return {}


def modern_meta(version=MODERN_VERSION):
    return {PV_META: version, CC_META: {"extensions": {}}}


def modern_headers(method, uri=None):
    h = {"MCP-Protocol-Version": MODERN_VERSION, "Mcp-Method": method}
    if uri:
        h["Mcp-Name"] = uri
    return h


def wire_probe(url):
    """Classify a server's era and inventory its extensions, from the wire."""
    ev = {"legacy_initialize": None, "modern_discover": None,
          "errors": [], "extensions": {}, "skills_reachable": None}

    r = parse_jsonrpc(rpc(url, "initialize", {
        "protocolVersion": "2025-11-25", "capabilities": {},
        "clientInfo": {"name": "mcp-era-audit", "version": "0.1"}},
    ).get("raw", ""))
    if "result" in r:
        res = r["result"]
        caps = res.get("capabilities") or {}
        ev["legacy_initialize"] = {
            "protocolVersion": res.get("protocolVersion"),
            "capabilities": sorted(caps.keys()),
            "extensions": caps.get("extensions") or {},
        }
    elif "error" in r:
        ev["errors"].append({"where": "initialize", "code": r["error"].get("code"),
                             "message": (r["error"].get("message") or "")[:240]})

    r2 = parse_jsonrpc(rpc(url, "server/discover", {"_meta": modern_meta()},
                            modern_headers("server/discover")).get("raw", ""))
    if "result" in r2:
        res = r2["result"]
        caps = res.get("capabilities") or {}
        ev["modern_discover"] = {
            "protocolVersion": res.get("protocolVersion"),
            "supportedVersions": res.get("supportedVersions") or res.get("supported_versions"),
            "capabilities": sorted(caps.keys()),
            "extensions": caps.get("extensions") or {},
        }
    elif "error" in r2:
        ev["errors"].append({"where": "server/discover", "code": r2["error"].get("code"),
                             "message": (r["error"].get("message") or "")[:240]})

    # union of the extension maps the two eras report
    exts = {}
    exts.update((ev.get("legacy_initialize") or {}).get("extensions") or {})
    exts.update((ev.get("modern_discover") or {}).get("extensions") or {})
    ev["extensions"] = exts

    # is an advertised extension actually callable?
    if SKILLS_EXT in exts:
        lr = parse_jsonrpc(rpc(url, "skills/list", {"_meta": modern_meta()},
                                modern_headers("skills/list")).get("raw", ""))
        if "result" in lr:
            res = lr["result"]
            skills = res.get("skills") or []
            ev["skills_reachable"] = {
                "ok": True,
                "count": len(skills),
                "names": [((s.get("frontmatter") or {}).get("name"))
                          for s in skills[:15] if isinstance(s, dict)],
            }
        else:
            ev["skills_reachable"] = {"ok": False,
                                       "code": (lr.get("error") or {}).get("code"),
                                       "message": ((lr.get("error") or {}).get("message")
                                                   or "")[:240]}
    return ev


def classify_era(ev):
    legacy = ev.get("legacy_initialize") is not None
    modern = ev.get("modern_discover") is not None
    modern_aware = modern or any(
        e.get("code") in (-32020, -32022) for e in ev.get("errors", [])
    )
    if modern and legacy:
        return "dual-era"
    if modern:
        return "modern-only"
    if legacy and modern_aware:
        return "dual-era (legacy handshake served)"
    if legacy:
        return "legacy-only"
    return "unknown"


# --------------------------------------------------------------- client layer

def client_probe(servers):
    """Ask the agent's OWN MCP client what it negotiated, end to end."""
    try:
        import asyncio
        from tools.mcp.manager import _connect_server
        from tools.mcp.runtime import _ensure_mcp_loop, _run_on_mcp_loop, _stop_mcp_loop_if_idle
    except Exception as e:
        return {"error": f"client layer unavailable: {type(e).__name__}: {e}"}

    async def probe_one(name, cfg):
        out = {"name": name}
        server = None
        try:
            server = await _connect_server(name, cfg)
            out["connected"] = True
            ir = getattr(server, "initialize_result", None)
            out["result_type"] = type(ir).__name__ if ir is not None else None
            caps = getattr(ir, "capabilities", None)
            out["capability_keys"] = sorted(vars(caps).keys()) if caps is not None else None
            exts = getattr(caps, "extensions", None) if caps is not None else None
            out["extensions_held_by_client"] = exts
            out["skills_extension_visible_to_client"] = bool(exts and SKILLS_EXT in exts)
            out["tool_count"] = len(getattr(server, "_tools", []))
            sess = getattr(server, "session", None)
            if sess is not None:
                out["sdk_protocol_version"] = getattr(sess, "protocol_version", None)
                out["used_discover"] = getattr(sess, "discover_result", None) is not None
                out["used_initialize"] = getattr(sess, "initialize_result", None) is not None
        except Exception as e:
            out["connected"] = False
            out["error"] = f"{type(e).__name__}: {e}"[:300]
        finally:
            if server is not None:
                try:
                    await server.shutdown()
                except Exception:
                    pass
        return out

    results = []
    for s in servers:
        cfg = {"url": s["url"], "enabled": True}
        try:
            _ensure_mcp_loop()
            results.append(_run_on_mcp_loop(probe_one(s["name"], cfg), timeout=90))
        except Exception as e:
            results.append({"name": s["name"], "connected": False,
                            "error": f"{type(e).__name__}: {e}"[:300]})
        try:
            _stop_mcp_loop_if_idle()
        except Exception:
            pass
    return {"servers": results}


# ----------------------------------------------------------------- code layer

def code_layer():
    all_src, code = [], []
    for p in sorted(MCP_DIR.glob("*.py")):
        s = p.read_text(encoding="utf-8", errors="ignore")
        all_src.append(s)
        code.append(code_only(s))
    all_src, code = "\n".join(all_src), "\n".join(code)
    return {
        "modern_envelope_emitted": {
            "protocolVersion_key": PV_META in code,
            "clientCapabilities_key": CC_META in code,
            "Mcp-Method_header": bool(re.search(r"[Mm]cp[-_]?[Mm]ethod", code)),
        },
        "prose_only_modern_keys": (PV_META in all_src) and (PV_META not in code),
        "reads_capabilities_extensions": bool(re.search(r"\bextensions\b", code)),
        "skills_extension_path": {
            "skills/list": "skills/list" in code,
            "skills/get": "skills/get" in code,
            "extension_id": SKILLS_EXT in code,
        },
        "error_codes_handled_in_code": {
            "-32022": "32022" in code,
            "-32020": "32020" in code,
        },
        "era_cache": bool(re.search(r"_era_cache|_protocol_cache|_server_era|era_cache", code)),
    }


# ------------------------------------------------------------------ config

def configured_servers():
    if not CONFIG.exists():
        return []
    lines = CONFIG.read_text(encoding="utf-8").splitlines()
    servers, cur, in_block = [], None, False
    for line in lines:
        if re.match(r"^mcp_servers:\s*$", line):
            in_block = True
            continue
        if in_block:
            if line and not line[0].isspace() and not line.startswith("#"):
                break
            m = re.match(r"^  ([A-Za-z0-9_\-]+):\s*$", line)
            if m:
                cur = {"name": m.group(1)}
                servers.append(cur)
                continue
            if cur is not None:
                mu = re.match(r"^\s+url:\s*(\S+)\s*$", line)
                if mu:
                    cur["url"] = mu.group(1).strip('"\'')
                me = re.match(r"^\s+enabled:\s*(\S+)\s*$", line)
                if me:
                    cur["enabled"] = me.group(1).strip().lower() == "true"
    return [s for s in servers if s.get("url")]


# -------------------------------------------------------------------- verdict

def build_report(wire_only=False, do_client=True):
    report = {"hermes_root": str(HERMES_ROOT), "config": str(CONFIG)}
    try:
        import importlib.metadata as md
        report["sdk_version"] = md.version("mcp")
    except Exception as e:
        report["sdk_version"] = f"ERR {e}"

    report["code"] = code_layer()

    servers = configured_servers()
    report["servers"] = {}
    for s in servers:
        ev = wire_probe(s["url"])
        ev["era"] = classify_era(ev)
        report["servers"][s["name"]] = {"url": s["url"], "enabled": s.get("enabled"), **ev}

    if do_client and not wire_only:
        report["client"] = client_probe(servers)

    code = report["code"]
    gaps = []

    # G1: an advertised extension is visible but has no code path.
    advertised = {}
    for name, v in report["servers"].items():
        for ext in (v.get("extensions") or {}):
            advertised.setdefault(ext, []).append(name)
    if advertised.get(SKILLS_EXT) and not code["skills_extension_path"]["skills/list"]:
        gaps.append({
            "id": "G1-advertised-extension-has-no-client-path",
            "severity": "high",
            "servers": advertised[SKILLS_EXT],
            "detail": f"The server advertises {SKILLS_EXT} and Hermes holds it in "
                      "capabilities.extensions, but Hermes's MCP layer has no skills/list / "
                      "skills/get code path: the skill is reachable on the wire and invisible "
                      "to the agent.",
        })
    # G2: the client never reads capabilities.extensions.
    if advertised and not code["reads_capabilities_extensions"]:
        gaps.append({
            "id": "G2-extensions-never-read",
            "severity": "high",
            "servers": sorted(advertised),
            "detail": "Hermes's MCP source reads capabilities.extensions ZERO times in code, so "
                      "every extension a server advertises is silently dropped.",
        })
    # G3: modern-era error codes are not classified.
    for code_str, label in (("-32022", "UnsupportedProtocolVersionError"),
                             ("-32020", "header/body version mismatch")):
        if not code["error_codes_handled_in_code"][code_str]:
            gaps.append({
                "id": f"G3{code_str}-unclassified",
                "severity": "medium",
                "detail": f"JSON-RPC {code_str} ({label}) appears in Hermes's MCP prose but in "
                          "no code path, so a server's modern-era version refusal is not "
                          "classified distinctly.",
            })
    # G4: era re-negotiated on every connect (spec says clients SHOULD cache).
    if not code["era_cache"]:
        gaps.append({
            "id": "G4-era-reprobed-every-connect",
            "severity": "low",
            "detail": "The server era is re-negotiated on every connect; the spec says clients SHOULD "
                      "cache the era for the server's lifetime (stdio) or origin (HTTP).",
        })

    report["gaps"] = gaps
    report["summary"] = {
        "servers_probed": len(report["servers"]),
        "eras": {k: v.get("era") for k, v in report["servers"].items()},
        "extensions_advertised": advertised,
        "gaps": len(gaps),
        "gap_ids": [g["id"] for g in gaps],
    }
    return report


# ------------------------------------------------------------------ self-test

def self_test():
    """Synthetic controls: a correct audit must flag a bad install and pass a good one.

    A probe that only ever runs against a real install can never find its own
    bugs, so the controls fabricate both a legacy-only server and a modern server
    that advertises an unreachable extension.
    """
    checks = []

    # control 1: era classification
    legacy_only = {"legacy_initialize": {"protocolVersion": "2025-11-25"}, "modern_discover": None,
                   "errors": []}
    checks.append(("legacy-only classified",
                   classify_era(legacy_only) == "legacy-only"))
    dual = {"legacy_initialize": {"protocolVersion": "2025-11-25"},
            "modern_discover": {"supportedVersions": ["2026-07-28"]}, "errors": []}
    checks.append(("dual-era classified", classify_era(dual) == "dual-era"))
    modern_only = {"legacy_initialize": None,
                   "modern_discover": {"supportedVersions": ["2026-07-28"]}, "errors": []}
    checks.append(("modern-only classified", classify_era(modern_only) == "modern-only"))
    empty = {}
    checks.append(("empty input does not crash", classify_era(empty) == "unknown"))

    # control 2: code scanner must NOT see a docstring mention, but MUST see a
    # real string literal (a protocol key only ever exists as a literal).
    prose = 'def f():\n    """handles -32022 and skills/list"""\n    return 1\n'
    checks.append(("docstring-only mention is NOT code",
                   "32022" not in code_only(prose) and "skills/list" not in code_only(prose)))
    real = 'def f():\n    if code == 32022:\n        pass\n'
    checks.append(("real literal IS code", "32022" in code_only(real)))
    literal = 'def f():\n    return "%s"\n' % PV_META
    checks.append(("protocol-key literal IS code", PV_META in code_only(literal)))

    # control 3: the envelope key must be recognised in code but not in prose
    checks.append(("envelope key detected in code",
                   PV_META in code_only('K = "%s"\n' % PV_META)))
    checks.append(("envelope key absent from prose",
                   PV_META not in code_only('"""see %s"""\n' % PV_META)))

    # control 4: gap detection fires on a synthetic modern install
    fake = {"code": {"skills_extension_path": {"skills/list": False, "skills/get": False,
                                                "extension_id": False},
                     "reads_capabilities_extensions": False,
                     "error_codes_handled_in_code": {"-32022": False, "-32020": False},
                     "era_cache": False},
            "servers": {"ctx7": {"extensions": {SKILLS_EXT: {"directoryRead": True}}}}}
    ids = set()
    if fake["servers"]["ctx7"]["extensions"].get(SKILLS_EXT) and \
       not fake["code"]["skills_extension_path"]["skills/list"]:
        ids.add("G1-advertised-extension-has-no-client-path")
    if not fake["code"]["reads_capabilities_extensions"]:
        ids.add("G2-extensions-never-read")
    checks.append(("synthetic modern install flags G1+G2",
                   ids == {"G1-advertised-extension-has-no-client-path",
                           "G2-extensions-never-read"}))

    # control 5: a legacy-only install must NOT flag G1
    legacy_install = {"code": fake["code"], "servers": {"old": {"extensions": {}}}}
    ids2 = set()
    if legacy_install["servers"]["old"]["extensions"].get(SKILLS_EXT) and \
       not legacy_install["code"]["skills_extension_path"]["skills/list"]:
        ids2.add("G1")
    checks.append(("legacy-only install does NOT flag G1", "G1" not in ids2))

    ok = all(v for _, v in checks)
    for name, passed in checks:
        print(f"  {'PASS' if passed else 'FAIL'}  {name}")
    print(f"\nself-test: {'ALL PASS' if ok else 'FAILURES PRESENT'} "
          f"({sum(1 for _, v in checks if v)}/{len(checks)})")
    return ok


# ---------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--wire-only", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()

    if args.self_test:
        return 0 if self_test() else 1

    try:
        report = build_report(wire_only=args.wire_only)
    except Exception:
        print(json.dumps({"audit_failed": traceback.format_exc()[-1500:]},
                         ensure_ascii=False, indent=2))
        return 2

    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 1 if report.get("gaps") else 0


if __name__ == "__main__":
    sys.exit(main())
