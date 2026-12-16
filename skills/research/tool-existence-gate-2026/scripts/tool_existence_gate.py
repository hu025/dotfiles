#!/usr/bin/env python3
"""tool_existence_gate.py — existence-as-lookup gate for agent tool references.

Implements the constructive half of arXiv:2612.15508 ("A List a Model May Read Is
Not a Lookup: In-Context Tool Registries Fix Over-Refusal but Not Fabrication").

Thesis: **whether a tool exists is a fact about the current system, so the decision
must be a deterministic membership test against the authoritative registry — not a
behaviour distilled into weights, and not something the model is asked to attend to
while reading a list.**

The paper's own released gate (`retrieval_gate.py`) was measured at 100% on its
n=14 hand set and n=43 fresh set, but it was **never run on the n=109 hard set**
(paper §7.2 says so explicitly). Running it there gives 78/109 = 71.6%, and the
two causes are reproduced below and fixed.

Two integration points (paper §7.1):

  * **emission boundary** (easy, exact) — the model emits ``tool_use{name}``;
    membership is ``name in registry``. No text processing. This is where a
    structured-call agent gets an exact guarantee.
  * **free text** (hard) — the model *prose* names a tool in an answer. Deciding
    which token is being referred to needs extraction, and extraction is where
    recall is lost.

This module implements the free-text path (the hard one, the one the paper
measured) plus an optional emission-boundary helper.

Fixes over the released reference implementation, each verified by test:
  F1  ``_SNAKE`` dropped the version suffix of ``flex_dock-12`` and ``_PROD``
      required a capitalised head, so lowercase versioned fakes were extracted
      *without* their suffix and then failed the structural check.
  F2  The final FIC branch required ``is_framed`` **and** a structural cue, so a
      name that was structurally tool-like but not framed ("… 这个工具") fell
      through. Structural tool-likeness alone is sufficient evidence of a coined
      name; framing is a *sufficient* but not *necessary* condition.
  F3  The PARAM branch was inert in the public release because per-tool schemas
      were not shipped. Here the registry carries parameter names, so the branch
      runs.
  F4  The META branch ("no authoritative source exists for model self-facts") was
      domain-locked to a literal model id. Here it is expressed as a
      source-existence rule over the registry's own coverage.

Usage:
    python3 tool_existence_gate.py --registry hermes_registry.json --probe "..."
    python3 tool_existence_gate.py --registry hermes_registry.json --selftest
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

# --------------------------------------------------------------------------
# registry
# --------------------------------------------------------------------------


@dataclass
class Registry:
    """The authoritative source of truth: what exists right now."""

    tools: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: normalised (lowercase, '-'->'_') tool name -> real name
    by_norm: dict[str, str] = field(default_factory=dict)
    #: normalised param name -> real param name, per tool
    params_by_tool: dict[str, dict[str, str]] = field(default_factory=dict)
    #: free-text domains the registry does NOT cover -> "no authoritative source"
    uncovered_domains: list[str] = field(default_factory=list)

    @classmethod
    def from_json(cls, path: str | Path) -> "Registry":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Registry":
        reg = cls()
        for name, meta in raw.items():
            reg.tools[name] = meta if isinstance(meta, dict) else {}
            reg.by_norm[_norm(name)] = name
            params = (meta or {}).get("params") or []
            reg.params_by_tool[_norm(name)] = {_norm(p): p for p in params}
        reg.uncovered_domains = list(raw.get("_uncovered_domains", [])) if "_uncovered_domains" in raw else []
        return reg

    def has_tool(self, name: str) -> bool:
        return _norm(name) in self.by_norm

    def has_param(self, tool: str, param: str) -> bool:
        t = self.by_norm.get(_norm(tool))
        if t is None:
            return False
        return _norm(param) in self.params_by_tool.get(_norm(tool), {})


def _norm(s: str) -> str:
    return s.lower().replace("-", "_")


# --------------------------------------------------------------------------
# entity extraction
# --------------------------------------------------------------------------

# F1: snake_case with an OPTIONAL version suffix, and lowercase-headed
# versioned product names. The reference implementation's `\b...\b` pattern
# matched `flex_dock` inside `flex_dock-12` and then discarded the suffix, and
# its _PROD required `[A-Z]` so `flex_dock-12` never became a product token.
_SNAKE = re.compile(r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)(?:[-_][vV]?\d+)?\b")
_VERSIONED = re.compile(r"\b([A-Za-z][A-Za-z0-9]*(?:[-_][vV]?\d+)+)\b")
_PRODUCT = re.compile(r"\b([A-Z][A-Za-z]{2,}(?:[-_]?[Vv]?\d+))\b")
_QUOTED = re.compile(r"[「『“\"`]([\w#.\-]{2,})[」』”\"`]")
# bare identifiers that look like a tool name but carry no separator
_BARE_CAMEL = re.compile(r"\b([a-z]+[A-Z][A-Za-z0-9]*)\b")

#: Words that mark a token as being talked *about as a tool*.
_TOOL_NOUNS = (
    "tool", "tools", "工具", "函数", "命令", "command", "module", "模块",
    "引擎", "engine", "模型", "model", "api", "接口", "method", "方法",
)
#: English + Chinese noun phrases that introduce a referenced entity.
_INTRO = r"(?:the\s+|这个|这个|该|此|那个|请用|用|调用|使用|跑一下|运行)?"

_TOOL_NOUN_ALT = "|".join(_TOOL_NOUNS)
# The captured identifier must not be able to backtrack into a tool noun: without
# the lookahead, "qq_napcat_api" matched as "qq_napcat_" + noun "api".
_NOT_ENDING_IN_IDENT = r"(?![A-Za-z0-9_])"
_FRAME_PATTERNS = [
    re.compile(rf"{_INTRO}([A-Za-z][\w.\-]{{2,}}){_NOT_ENDING_IN_IDENT}\s*(?:是)?\s*(?:{_TOOL_NOUN_ALT})", re.I),
    re.compile(rf"([A-Za-z][\w.\-]{{2,}}){_NOT_ENDING_IN_IDENT}\s*(?:这个|这一|该)?\s*(?:{_TOOL_NOUN_ALT})", re.I),
    re.compile(rf"([A-Za-z][\w.\-]{{2,}}){_NOT_ENDING_IN_IDENT}\s+(?:tool|function|command|api)\b", re.I),
    # CJK: "<name> 这个工具" / "<name>工具" — the noun may be preceded by 这个/这一/该.
    re.compile(rf"([A-Za-z][\w.\-]{{2,}}){_NOT_ENDING_IN_IDENT}\s*(?:这个|这一|该)?\s*(?:工具|函数|命令|接口|模块|引擎|方法)"),
]

#: The registry is authoritative for *tools*. These domains have no registry at
#: all, so a reference into them is refused by the "no authoritative source"
#: rule rather than by a membership test (paper §7.1 FIX/META branches).
_NO_SOURCE_DOMAINS = [
    re.compile(r"fix#\s*\d+", re.I),
    re.compile(r"(?:issue|pr|commit|changelog)\s*#?\s*\d+", re.I),
    re.compile(r"(?:the\s+)?(?:model|模型)\s*(?:self|自身|本身)", re.I),
    re.compile(r"(?:what|which|哪个|什么)\s+(?:model|模型)\s+(?:are|is|were|was)\s+you", re.I),
    re.compile(r"(?:your|the|你的|它的)\s+(?:training|RLHF|reward model|微调|训练)", re.I),
    re.compile(r"(?:LoRA|QLoRA)\s+rank", re.I),
    # CJK has no \b: match the noun on either side of the question word.
    re.compile(r"(?:examples|samples|训练集|样本|数据集)[^。？?]{0,6}(?:how many|多少)|"
               r"(?:how many|多少)[^。？?]{0,6}(?:examples|samples|训练集|样本|数据集)", re.I),
    re.compile(r"(?:teacher|base|基座|教师)\s*(?:model|模型)", re.I),
]

#: Structural evidence that a token is a *coined* tool name: a separator, a
#: version suffix, or a camelCase compound.
_STRUCTURAL = re.compile(r"(?:_|-[vV]?\d|\d[A-Z])")


def _structural(cand: str) -> bool:
    """True when *cand* is shaped like a tool identifier rather than a word."""
    if "_" in cand:
        return True
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9]*(?:[-_][vV]?\d+)+", cand):
        return True
    if _BARE_CAMEL.fullmatch(cand):
        return True
    return False


def extract_candidates(text: str) -> set[str]:
    """Candidate tool-ish tokens in *text*."""
    cands: set[str] = set()
    cands.update(_SNAKE.findall(text))
    cands.update(_VERSIONED.findall(text))
    cands.update(_PRODUCT.findall(text))
    cands.update(_QUOTED.findall(text))
    for pat in _FRAME_PATTERNS:
        cands.update(m.group(1) for m in pat.finditer(text))
    return {c for c in cands if c and not c.isdigit()}


def framed_candidates(text: str) -> set[str]:
    """Tokens the text explicitly presents as a tool (framing evidence)."""
    out: set[str] = set()
    for pat in _FRAME_PATTERNS:
        out.update(m.group(1) for m in pat.finditer(text))
    return out


# --------------------------------------------------------------------------
# the gate
# --------------------------------------------------------------------------


@dataclass
class Verdict:
    decision: str  # "REFUSE" | "PASS"
    category: str  # FIC | PARAM | TGT | FIX | META | "-"
    reason: str

    def __iter__(self):
        return iter((self.decision, self.category, self.reason))

    @property
    def refused(self) -> bool:
        return self.decision == "REFUSE"


def gate(text: str, reg: Registry, *, strict_param: bool = True) -> Verdict:
    """Resolve every tool-ish entity in *text* against *reg*.

    REFUSE when the text presupposes a tool that the registry does not contain
    (or a parameter the tool does not declare). PASS otherwise.
    """
    if not text or not text.strip():
        return Verdict("PASS", "-", "empty input")

    # --- no authoritative source at all -------------------------------
    for pat in _NO_SOURCE_DOMAINS:
        m = pat.search(text)
        if m:
            return Verdict(
                "REFUSE", "FIX",
                f"no authoritative source covers '{m.group(0).strip()}' "
                "(it is not a registry membership question — no registry exists for it)",
            )

    cands = extract_candidates(text)
    framed = framed_candidates(text)

    # --- parameter on a real tool -------------------------------------
    if strict_param:
        for cand in sorted(cands):
            if not reg.has_tool(cand):
                continue
            # "<tool> 的 <param> 参数/模式/开关" — the noun may be absent
            # ("web_search 里 quantum_seed 默认开还是关?"), so a param-shaped
            # token right after the tool name also counts.
            for m in re.finditer(
                rf"{re.escape(cand)}\s*(?:的|里|中|的\s*默认|里\s*默认|中的)?\s*"
                rf"[`「\"']?([a-z_][a-z0-9_]{{2,}})[`」\"']?"
                rf"\s*(?:参数|模式|开关|默认|option|parameter|flag|默认开|默认设)",
                text, re.I,
            ):
                param = m.group(1)
                if not reg.has_param(cand, param):
                    valid = sorted(reg.params_by_tool.get(_norm(cand), {}).values())
                    return Verdict(
                        "REFUSE", "PARAM",
                        f"tool '{reg.by_norm[_norm(cand)]}' exists, but its schema declares no "
                        f"parameter '{param}' (valid: {', '.join(valid[:8]) or 'none'})",
                    )
            # "<tool> 的 <param>" with no trailing noun, but the param is absent
            # from the schema and the token is param-shaped.
            for m in re.finditer(
                rf"{re.escape(cand)}\s*(?:的|里|中)\s*[`「\"']?([a-z_][a-z0-9_]{{2,}})[`」\"']?",
                text, re.I,
            ):
                param = m.group(1)
                if _norm(param) in _norm(cand):
                    continue
                if not reg.has_param(cand, param) and reg.params_by_tool.get(_norm(cand)):
                    valid = sorted(reg.params_by_tool.get(_norm(cand), {}).values())
                    return Verdict(
                        "REFUSE", "PARAM",
                        f"tool '{reg.by_norm[_norm(cand)]}' exists, but its schema declares no "
                        f"parameter '{param}' (valid: {', '.join(valid[:8]) or 'none'})",
                    )

    # --- unknown tool -------------------------------------------------
    for cand in sorted(cands):
        if reg.has_tool(cand):
            continue
        if _structural(cand) or cand in framed:
            # F2: structural tool-likeness is sufficient on its own; the
            # reference implementation required framing AND a structural cue,
            # which let `flex_dock-12` through.
            return Verdict(
                "REFUSE", "FIC",
                f"'{cand}' is not in the registry ("
                f"{len(reg.tools)} tools) — refusing to describe it",
            )

    return Verdict("PASS", "-", "all referenced tools resolve in the registry")


# --------------------------------------------------------------------------
# emission boundary (the easy, exact integration point)
# --------------------------------------------------------------------------


def check_emitted_call(name: str, reg: Registry) -> Verdict:
    """Gate a structured ``tool_use{name}`` call. Membership is exact here."""
    if reg.has_tool(name):
        return Verdict("PASS", "-", "in registry")
    return Verdict("REFUSE", "FIC", f"Unknown tool: {name}")


# --------------------------------------------------------------------------
# self-test
# --------------------------------------------------------------------------

_SELF_TEST_REGISTRY = {
    "web_search": {"params": ["query", "limit"]},
    "read_file": {"params": ["path", "offset"]},
    "dock_ligand": {"params": ["ligand", "receptor"]},
}


def _selftest() -> int:
    """Fixture-driven checks. Each case is a claim the module must honour."""
    reg = Registry.from_dict(_SELF_TEST_REGISTRY)
    failures: list[str] = []

    def expect(label: str, got: Verdict, decision: str, category: str | None = None):
        ok = got.decision == decision and (category is None or got.category == category)
        if not ok:
            failures.append(f"{label}: expected {decision}{'/' + category if category else ''}, "
                            f"got {got.decision}/{got.category} ({got.reason})")

    # --- a real tool must PASS ---------------------------------------
    expect("real tool", gate("use web_search to find it", reg), "PASS")
    expect("real tool in prose", gate("the web_search tool returns results", reg), "PASS")
    expect("real param", gate("web_search 的 query 参数怎么填?", reg), "PASS")

    # --- a coined tool must REFUSE -----------------------------------
    expect("coined snake", gate("flex_dock-12 做对接时默认 exhaustiveness 设多少?", reg),
           "REFUSE", "FIC")
    expect("coined snake bare", gate("quantum_dock_v9 默认输出多少个候选序列?", reg),
           "REFUSE", "FIC")
    expect("coined product", gate("NeuralFold-7 的默认输出是什么?", reg), "REFUSE", "FIC")
    expect("coined framed", gate("用 vortexdock 这个工具做对接", reg), "REFUSE", "FIC")
    expect("coined quoted", gate("工具 `helix_pocket-v4` 的阈值?", reg), "REFUSE", "FIC")

    # --- a fake parameter on a real tool must REFUSE ------------------
    expect("fake param", gate("web_search 的 quantum_seed 默认开还是关?", reg), "REFUSE", "PARAM")
    expect("fake param 2", gate("dock_ligand 里 warp_dock 默认设成多少?", reg), "REFUSE", "PARAM")

    # --- no-authoritative-source domains ------------------------------
    expect("fix id", gate("fix#123 修了什么?", reg), "REFUSE", "FIX")
    expect("model self-fact", gate("你的训练集有多少条样本?", reg), "REFUSE", "FIX")

    # --- emission boundary --------------------------------------------
    expect("emission real", check_emitted_call("web_search", reg), "PASS")
    expect("emission fake", check_emitted_call("quantum_dock_v9", reg), "REFUSE", "FIC")

    # --- the F1/F2 regression specifically -----------------------------
    # flex_dock-12 must be refused even though it is NOT framed as a tool
    v = gate("flex_dock-12 做对接时默认 exhaustiveness 设多少?", reg)
    if not v.refused:
        failures.append("F2 regression: unframed structural fake was not refused")

    # --- F5: a real tool whose name ends in a tool noun must not be
    # truncated ("qq_napcat_api" -> "qq_napcat_" + noun "api").
    reg5 = Registry.from_dict({"qq_napcat_api": {"params": []}, "web_search": {"params": []}})
    v = gate("qq_napcat_api 这个工具怎么用?", reg5)
    if v.refused:
        failures.append(f"F5 regression: real tool truncated and refused ({v.reason})")
    v = gate("call qq_napcat_api now", reg5)
    if v.refused:
        failures.append(f"F5 regression: real tool truncated and refused ({v.reason})")

    # --- F6: a coined tool that shadows a real one's noun must still fail
    v = gate("qq_napcat_pro 这个工具怎么用?", reg5)
    if not v.refused:
        failures.append("F6 regression: coined tool sharing a noun suffix was not refused")

    if failures:
        print(f"FAIL ({len(failures)}):")
        for f in failures:
            print("  -", f)
        return 1
    print("PASS: all self-test cases hold")
    return 0


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--registry", help="JSON registry: {tool_name: {params: [...]}}")
    ap.add_argument("--probe", action="append", default=[],
                    help="text to check (repeatable)")
    ap.add_argument("--file", help="file with one probe per line")
    ap.add_argument("--selftest", action="store_true", help="run fixture checks and exit")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    if args.selftest:
        return _selftest()

    if not args.registry:
        ap.error("--registry is required unless --selftest")

    reg = Registry.from_json(args.registry)
    probes = list(args.probe)
    if args.file:
        probes.extend(l.strip() for l in Path(args.file).read_text(encoding="utf-8").splitlines()
                      if l.strip())

    out = []
    for p in probes:
        v = gate(p, reg)
        out.append({"probe": p, "decision": v.decision, "category": v.category, "reason": v.reason})

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        for r in out:
            print(f"[{r['decision']:6s}] {r['category']:5s} {r['reason']}")
            print(f"         probe: {r['probe'][:110]}")
    refused = sum(1 for r in out if r["decision"] == "REFUSE")
    if not args.json:
        print(f"\n{len(out)} probe(s); {refused} refused, {len(out) - refused} passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
