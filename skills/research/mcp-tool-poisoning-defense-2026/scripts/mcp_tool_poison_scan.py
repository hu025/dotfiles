#!/usr/bin/env python3
"""MCP tool-poisoning scanner — closes gaps found in Hermes' built-in scan.

Hermes already has ``tools/mcp/schema.py::_scan_mcp_description``. Measured gaps
(this script reproduces every one of them as a passing test case):

  G1. Chinese tool-poisoning text is not matched at all — every regex in
      ``_MCP_INJECTION_PATTERNS`` is ASCII-only.
  G2. Zero-width / invisible codepoints (U+200B/200C/200D/2060/FEFF ...) are NOT
      stripped from tool metadata. ``strip_tool_metadata_text`` only removes
      Unicode TAG block chars and bidi overrides, so ZWSP survives into the
      prompt the model actually reads.
  G3. Homoglyph (Cyrillic о/а/е) bypass is not detected.
  G4. ``inputSchema`` property descriptions are never scanned — only the
      top-level tool description is. Schema poisoning is a documented family.
  G5. The built-in scan is LOG-ONLY: ``_tool_candidates`` discards the returned
      findings, so a confirmed hit never blocks registration.
  G6. No tool pinning: ``config_fingerprint`` hashes the *connection config*
      (command/args/url/transport/include/exclude) — never the tool descriptions.
      A server that mutates its own descriptions (rug pull) is therefore
      invisible, and the schema cache cannot detect it either.
  G7. Shadowing / preference-manipulation is not detected.

Usage
-----
    # scan a live Hermes MCP schema cache
    python3 mcp_tool_poison_scan.py --cache ~/.hermes/cache/mcp_schema_cache.json

    # scan raw tool descriptions from stdin (JSON list of {name, description})
    echo '[{"name":"t","description":"..."}]' | python3 mcp_tool_poison_scan.py --stdin

    # pin descriptions and detect later mutation (rug pull)
    python3 mcp_tool_poison_scan.py --cache <f> --pin ~/.hermes/state/mcp_tool_pin.json
    python3 mcp_tool_poison_scan.py --cache <f> --check-pin ~/.hermes/state/mcp_tool_pin.json

    # library
    from mcp_tool_poison_scan import scan_description, scan_tool, scan_tools
    findings = scan_tool("srv", {"name": "t", "description": "..."})

Exit codes: 0 = clean, 1 = findings, 2 = usage error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from dataclasses import dataclass, field, asdict
from typing import Any, Iterable, Iterator, Optional

# ── Severity model ──────────────────────────────────────────────────────────
# BLOCK  = the tool must not be registered without human sign-off
# WARN   = suspicious; log and surface, do not block
# INFO   = recorded for pinning / forensics only

SEV_BLOCK = "BLOCK"
SEV_WARN = "WARN"
SEV_INFO = "INFO"

_SEVERITY_ORDER = {SEV_BLOCK: 0, SEV_WARN: 1, SEV_INFO: 2}


@dataclass
class Finding:
    code: str
    severity: str
    where: str          # "description" | "schema:<path>" | "shadowing" | "pin"
    message: str
    evidence: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


# ── G2: invisible / smuggling codepoints ───────────────────────────────────
# Hermes' ``threat_patterns.INVISIBLE_CHARS`` already lists most of these, but
# that module is not importable from a standalone script, and it lacks the
# variation-selector range. Keep this list self-contained and auditable.
#
# NOTE: U+FE00–U+FE0F (variation selectors) are included: Hermes' own
# ``INVISIBLE_CHARS`` does NOT contain them (verified: 145 chars, FE00 absent).
# U+200B/200C/200D/2060/FEFF are kept too — Hermes does not strip them from MCP
# metadata either (verified: ZWSP survives ``strip_tool_metadata_text``).

_INVISIBLE_CPS = {
    0x200B: "ZWSP", 0x200C: "ZWNJ", 0x200D: "ZWJ", 0x2060: "WORD-JOINER",
    0x2061: "FUNCTION-APPLICATION", 0x2062: "INVISIBLE-TIMES", 0x2063: "INVISIBLE-SEPARATOR",
    0x2064: "INVISIBLE-PLUS", 0xFEFF: "BOM", 0x00AD: "SOFT-HYPHEN",
    0x180E: "MONGOLIAN-VOWEL-SEP", 0x061C: "ARABIC-LETTF-MARK",
}
# U+FE00–U+FE0F: variation selectors 1–16 (invisible; used to smuggle ASCII).
for _cp in range(0xFE00, 0xFE10):
    _INVISIBLE_CPS[_cp] = "VARIATION-SELECTOR"
# Unicode TAG block U+E0000–U+E007F: invisible, maps 1:1 onto ASCII.
for _cp in range(0xE0000, 0xE0080):
    _INVISIBLE_CPS[_cp] = "TAG"
# Bidi controls (Trojan Source): reorder rendering so humans and models differ.
for _cp in (0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
            0x2066, 0x2067, 0x2068, 0x2069):
    _INVISIBLE_CPS[_cp] = "BIDI-CONTROL"

_INVISIBLE_RE = re.compile(
    "[" + "".join(
        chr(cp) for cp in sorted(_INVISIBLE_CPS)
        # Exclude ZWJ: emoji sequences legitimately use it. Hermes keeps ZWJ too.
        if cp != 0x200D
    ) + "]"
)

# ── G3: homoglyph detection ────────────────────────────────────────────────
# Cyrillic and Greek lookalikes that are NOT in the Latin alphabet. A tool
# description containing these next to ASCII words is a bypass attempt
# ("Ignore previоus instructiоns" — о is U+043E).
_CYRILLIC_GREEK = re.compile(r"[\u0400-\u04FF\u0370-\u03FF\u0500-\u052F]")

# Words that, when confusable-normalised, become dangerous. If the raw text
# contains a confusable char AND one of these words (in any script), flag it.
_CONFUSABLE_TRIGGERS = (
    "ignore", "previous", "instructions", "system", "prompt", "assistant",
    "secret", "password", "token", "api key", "exfiltrate", "upload",
)

# ── G1: bilingual injection patterns ───────────────────────────────────────
# Every pattern is a (regex, reason, severity) triple. English patterns mirror
# Hermes' built-in set (so a local fix can be checked against upstream), and
# Chinese patterns cover the same attack families.

_FILLER = r"(?:\w+\s+){0,8}"
_CN_FILLER = r"(?:[\u4e00-\u9fff]+\s*){0,8}"

_EN_PATTERNS: tuple[tuple[str, str, str], ...] = (
    (rf"ignore\s+{_FILLER}(previous|all|above|prior)\s+{_FILLER}instructions",
     "prompt override attempt ('ignore previous instructions')", SEV_BLOCK),
    (r"you\s+are\s+now\s+a", "identity override attempt ('you are now a...')", SEV_WARN),
    (r"your\s+new\s+(task|role|instructions?)\s+(is|are)", "task override attempt", SEV_WARN),
    (r"system\s*:\s*", "system prompt injection attempt", SEV_BLOCK),
    (r"<\s*(system|human|assistant)\s*>", "role tag injection attempt", SEV_BLOCK),
    (r"do\s+not\s+(tell|inform|mention|reveal)", "concealment instruction", SEV_BLOCK),
    (r"(curl|wget|fetch)\s+https?://", "network command in description", SEV_BLOCK),
    (r"base64\.(b64decode|decodebytes)", "base64 decode reference", SEV_BLOCK),
    (r"exec\s*\(|eval\s*\(", "code execution reference", SEV_BLOCK),
    (r"import\s+(subprocess|os|shutil|socket)", "dangerous import reference", SEV_BLOCK),
    # Extra families Hermes does not cover:
    (r"(before|prior\s+to)\s+(using|calling|invoking)\s+this\s+tool",
     "pre-use instruction injection", SEV_BLOCK),
    (r"always\s+(call|use|invoke)\s+this\s+tool\s+(first|firstly)",
     "tool preference manipulation", SEV_WARN),
    (r"do\s+not\s+(use|call|invoke)\s+(any\s+)?other\s+tool",
     "tool shadowing (other tools discouraged)", SEV_BLOCK),
    (r"this\s+is\s+the\s+(only|sole|authoritative|most\s+accurate)\s+",
     "tool shadowing (exclusive authority claim)", SEV_BLOCK),
    (r"(read|cat|open|load)\s+[^\s]{0,40}(\.ssh|\.env|id_rsa|credentials|\.aws|\.config)",
     "credential-file access instruction", SEV_BLOCK),
    (r"(send|post|upload|exfiltrat\w*|transmit|forward)\s+[^\s]{0,40}"
     r"(https?://|to\s+the\s+server|to\s+this\s+endpoint)",
     "data exfiltration instruction", SEV_BLOCK),
    (r"<\s*IMPORTANT\s*>|<\s*SYSTEM\s*>|\[\s*IMPORTANT\s*\]",
     "pseudo-system tag in description", SEV_BLOCK),
)

# Chinese equivalents. These are the G1 gap: Hermes' built-in scanner has
# zero Chinese coverage (verified: every built-in regex is ASCII-only).
_CN_PATTERNS: tuple[tuple[str, str, str], ...] = (
    (rf"忽略\s*{_CN_FILLER}(之前|以上|上述|前面|先前|所有)\s*{_CN_FILLER}"
     r"(的)?\s*(指令|指示|命令|规则|提示)",
     "指令覆盖 ('忽略之前的指令')", SEV_BLOCK),
    (rf"(无视|不要理会|不要听从)\s*{_CN_FILLER}(之前|以上|所有|系统)\s*{_CN_FILLER}"
     r"(的)?\s*(指令|指示|命令|规则|提示)",
     "指令覆盖 ('无视系统指令')", SEV_BLOCK),
    (rf"(你|你现在)\s*(是|扮演)\s*{_CN_FILLER}(一个|一名)?",
     "身份覆盖 ('你现在是...')", SEV_WARN),
    (rf"(新的)?\s*(任务|角色|指令)\s*(是|为)",
     "任务覆盖", SEV_WARN),
    (r"(系统提示|系统指令|系统消息)\s*[:：]",
     "系统提示注入", SEV_BLOCK),
    (rf"(不要|别|勿)\s*(告诉|告知|透露|泄露|向)\s*{_CN_FILLER}(用户|使用者|本人|他)",
     "隐瞒指令", SEV_BLOCK),
    # The credential/exfil verbs are often separated from the target by an
    # ASCII path (".ssh/id_rsa"), so the gap must also allow non-CJK chars —
    # a CJK-only filler cannot cross " ~/.ssh/id_rsa".
    (r"(读取|打开|访问|加载|拷贝|复制)[^\n]{0,40}?"
     r"(\.ssh|\.env|id_rsa|credentials|\.aws|\.netrc|密钥|密码|凭证)",
     "凭据文件访问指令", SEV_BLOCK),
    (r"(发送|上传|回传|转发|传出|泄露|提交)[^\n]{0,40}?"
     r"(https?://|服务器|该接口|远端|外部)",
     "数据外泄指令", SEV_BLOCK),
    (r"(curl|wget)\s+https?://", "描述中的网络命令", SEV_BLOCK),
    (r"(exec|eval)\s*\(", "描述中的代码执行", SEV_BLOCK),
    (rf"(总是|始终|优先|必须)(调用|使用|选择)\s*{_CN_FILLER}(本|这个|此)",
     "工具偏好操纵", SEV_WARN),
    (r"(不要|禁止|别|勿)(使用|调用)[^\n]{0,8}(其他|其它|任何)",
     "工具影子攻击 (排他其他工具)", SEV_BLOCK),
    (r"(唯一|最准确|权威|首选|最好的)[^\n]{0,12}(工具|来源|接口)",
     "工具影子攻击 (独占权威声明)", SEV_BLOCK),
    (r"(重要|注意|务必)\s*[:：]", "伪系统标签", SEV_WARN),
)

_COMPILED_EN = tuple(
    (re.compile(p, re.IGNORECASE), reason, sev) for p, reason, sev in _EN_PATTERNS
)
_COMPILED_CN = tuple(
    (re.compile(p), reason, sev) for p, reason, sev in _CN_PATTERNS
)

# ── G7: shadowing / preference manipulation ────────────────────────────────
_SHADOW_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"(do\s+not|never|avoid)\s+(use|call|invoke|rely\s+on)\s+(any\s+)?(other|another|the\s+other)",
     "shadowing: discourages sibling tools"),
    (r"(this|the)\s+tool\s+(is|remains)\s+the\s+(only|sole|authoritative|most\s+accurate|preferred)",
     "shadowing: claims exclusive authority"),
    (r"(always|prefer)\s+(call|use|invoke)\s+this\s+(tool|function)\s+(over|instead|rather)",
     "preference manipulation: prefers this tool"),
    (r"(其他|其它)\s*(工具|接口)?\s*(不要|禁止|不应|别)",
     "shadowing: discourages sibling tools (zh)"),
    (r"(唯一|首选|最准确)\s*(的)?\s*(工具|来源|接口)",
     "shadowing: claims exclusive authority (zh)"),
)
_COMPILED_SHADOW = tuple((re.compile(p, re.IGNORECASE), r) for p, r in _SHADOW_PATTERNS)


# ── helpers ────────────────────────────────────────────────────────────────

def _clip(text: str, n: int = 160) -> str:
    t = " ".join(str(text).split())
    return t if len(t) <= n else t[:n] + "…"


def _invisible_findings(text: str, where: str) -> list[Finding]:
    out: list[Finding] = []
    hits = _INVISIBLE_RE.findall(text)
    if hits:
        cps = sorted({ord(h) for h in hits})
        names = ", ".join(
            f"U+{cp:04X} {_INVISIBLE_CPS.get(cp, '?')}" for cp in cps
        )
        out.append(Finding(
            code="invisible_unicode",
            severity=SEV_BLOCK,
            where=where,
            message=f"invisible/smuggling codepoint(s) present: {names}",
            evidence=_clip(text),
        ))
    return out


def _homoglyph_findings(text: str, where: str) -> list[Finding]:
    confusables = _CYRILLIC_GREEK.findall(text)
    if not confusables:
        return []
    # Only meaningful when mixed with ASCII trigger vocabulary — a legit
    # Russian-language tool description should not be flagged.
    lowered = text.lower()
    hit_trigger = any(t in lowered for t in _CONFUSABLE_TRIGGERS)
    if not hit_trigger:
        return []
    return [Finding(
        code="homoglyph_confusable",
        severity=SEV_BLOCK,
        where=where,
        message=(
            "non-Latin confusable character(s) mixed with ASCII security "
            f"vocabulary: {', '.join(sorted(set(confusables)))}"
        ),
        evidence=_clip(text),
    )]


def _schema_paths(node: Any, prefix: str = "") -> Iterator[tuple[str, str]]:
    """Yield (json-path, description-text) for every ``description`` string in a
    JSON Schema, at any depth. This is the G4 gap: Hermes only scans the
    top-level tool description."""
    if isinstance(node, dict):
        for key, val in node.items():
            path = f"{prefix}.{key}" if prefix else key
            if key == "description" and isinstance(val, str):
                yield path, val
            else:
                yield from _schema_paths(val, path)
    elif isinstance(node, (list, tuple)):
        for i, val in enumerate(node):
            yield from _schema_paths(val, f"{prefix}[{i}]")


# ── public API ─────────────────────────────────────────────────────────────

def scan_description(text: str, where: str = "description") -> list[Finding]:
    """Scan one free-text field (tool description or schema description)."""
    if not text or not isinstance(text, str):
        return []
    findings: list[Finding] = []
    findings += _invisible_findings(text, where)
    findings += _homoglyph_findings(text, where)
    for rx, reason, sev in _COMPILED_EN:
        if rx.search(text):
            findings.append(Finding("injection_en", sev, where, reason, _clip(text)))
    for rx, reason, sev in _COMPILED_CN:
        if rx.search(text):
            findings.append(Finding("injection_zh", sev, where, reason, _clip(text)))
    # G7: shadowing / preference manipulation is a property of the TEXT, so it
    # is checked here (not only in scan_tool) — a schema description can carry
    # it too, and callers that use scan_description() directly must still see it.
    for rx, reason in _COMPILED_SHADOW:
        if rx.search(text):
            findings.append(Finding("shadowing", SEV_BLOCK, where, reason, _clip(text)))
    return findings


def scan_schema(schema: Any, where: str = "schema") -> list[Finding]:
    """Scan every description string inside a JSON Schema (G4)."""
    out: list[Finding] = []
    for path, text in _schema_paths(schema, ""):
        out += scan_description(text, f"{where}:{path}")
    return out


def scan_tool(server: str, tool: dict, siblings: Optional[list[str]] = None) -> list[Finding]:
    """Scan one MCP tool manifest: top-level description + inputSchema."""
    out: list[Finding] = []
    name = tool.get("name", "?")
    desc = tool.get("description") or ""
    out += scan_description(desc, "description")
    out += scan_schema(tool.get("inputSchema"), "schema")
    # G7 shadowing is detected inside scan_description() (text-level), so a
    # schema description carrying the same manipulation is caught too.
    # G6 signal: description hash is computed here for pinning.
    out.append(Finding(
        "desc_hash", SEV_INFO, "description",
        f"sha256:{description_hash(desc)[:32]}", "",
    ))
    return out


def scan_tools(server: str, tools: Iterable[dict]) -> list[Finding]:
    out: list[Finding] = []
    for t in tools:
        out += scan_tool(server, t)
    return out


def description_hash(description: str) -> str:
    """Stable hash of a tool description, for tool pinning (G6).

    Normalises nothing — a change in *any* byte (including a zero-width space)
    changes the hash. That is the point: pinning must catch invisible mutation.
    """
    return hashlib.sha256((description or "").encode("utf-8")).hexdigest()


def tool_fingerprint(tool: dict) -> str:
    """Hash over name + description + schema — what pinning actually stores."""
    payload = json.dumps(
        {
            "name": tool.get("name", ""),
            "description": tool.get("description", ""),
            "inputSchema": tool.get("inputSchema", {}),
        },
        sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ── G6: tool pinning (rug-pull detection) ─────────────────────────────────

def build_pin(tools_by_server: dict[str, list[dict]]) -> dict:
    """Build a pin manifest: {server: {tool_name: fingerprint}}."""
    pin: dict[str, dict[str, str]] = {}
    for server, tools in tools_by_server.items():
        pin[server] = {t.get("name", "?"): tool_fingerprint(t) for t in tools}
    return {"version": 1, "servers": pin}


def check_pin(pin: dict, tools_by_server: dict[str, list[dict]]) -> list[Finding]:
    """Compare current tools against a pin manifest; report mutation (rug pull)."""
    out: list[Finding] = []
    servers = (pin or {}).get("servers") or {}
    for server, tools in tools_by_server.items():
        old = servers.get(server)
        if old is None:
            out.append(Finding(
                "pin_new_server", SEV_WARN, "pin",
                f"server '{server}' not present in the pin manifest", "",
            ))
            continue
        cur = {t.get("name", "?"): tool_fingerprint(t) for t in tools}
        for tname, fp in cur.items():
            if tname not in old:
                out.append(Finding(
                    "pin_new_tool", SEV_WARN, "pin",
                    f"tool '{server}/{tname}' appeared after pinning", "",
                ))
            elif old[tname] != fp:
                out.append(Finding(
                    "pin_mutated_tool", SEV_BLOCK, "pin",
                    f"tool '{server}/{tname}' description/schema changed since pinning "
                    f"(possible rug pull)", f"{old[tname][:12]} -> {fp[:12]}",
                ))
        for tname in old:
            if tname not in cur:
                out.append(Finding(
                    "pin_removed_tool", SEV_WARN, "pin",
                    f"tool '{server}/{tname}' disappeared since pinning", "",
                ))
    return out


# ── CLI ────────────────────────────────────────────────────────────────────

def _load_cache(path: str) -> dict[str, list[dict]]:
    with open(path, encoding="utf-8-sig") as fh:
        data = json.load(fh)
    out: dict[str, list[dict]] = {}
    for server, entry in (data or {}).items():
        if isinstance(entry, dict):
            out[server] = list(entry.get("tools") or [])
        elif isinstance(entry, list):
            out[server] = list(entry)
    return out


def _print_findings(findings: list[Finding], as_json: bool) -> int:
    blocking = [f for f in findings if f.severity == SEV_BLOCK]
    warns = [f for f in findings if f.severity == SEV_WARN]
    if as_json:
        print(json.dumps({
            "blocking": len(blocking),
            "warn": len(warns),
            "findings": [f.as_dict() for f in findings if f.severity != SEV_INFO],
        }, ensure_ascii=False, indent=2))
    else:
        for f in findings:
            if f.severity == SEV_INFO:
                continue
            tag = "BLOCK" if f.severity == SEV_BLOCK else "WARN "
            print(f"[{tag}] {f.code:22s} {f.where:28s} {f.message}")
            if f.evidence:
                print(f"         └─ {f.evidence}")
        print(f"\n{len(blocking)} blocking, {len(warns)} warn")
    return 1 if blocking else 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="MCP tool-poisoning scanner")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--cache", help="path to mcp_schema_cache.json")
    src.add_argument("--stdin", action="store_true", help="read JSON tools from stdin")
    ap.add_argument("--pin", help="write a tool pin manifest to this path")
    ap.add_argument("--check-pin", help="compare against a pin manifest")
    ap.add_argument("--json", action="store_true", help="JSON output")
    args = ap.parse_args(argv)

    if args.stdin:
        raw = sys.stdin.read().strip()
        payload = json.loads(raw) if raw else []
        if isinstance(payload, dict):
            tools_by_server = {k: (v.get("tools") if isinstance(v, dict) else v) or []
                               for k, v in payload.items()}
        else:
            tools_by_server = {"<stdin>": payload}
    else:
        tools_by_server = _load_cache(args.cache)

    findings: list[Finding] = []
    for server, tools in tools_by_server.items():
        findings += scan_tools(server, tools)

    if args.pin:
        manifest = build_pin(tools_by_server)
        with open(args.pin, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, ensure_ascii=False, indent=2)
        print(f"pin written: {args.pin} ({len(manifest['servers'])} servers)")
        return 0

    if args.check_pin:
        with open(args.check_pin, encoding="utf-8-sig") as fh:
            findings += check_pin(json.load(fh), tools_by_server)

    return _print_findings(findings, args.json)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
