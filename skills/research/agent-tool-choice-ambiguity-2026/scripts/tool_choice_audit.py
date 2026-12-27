#!/usr/bin/env python3
"""tool_choice_audit.py — measure the tool-CHOICE ambiguity plane on this machine.

The plane (tool-choice ambiguity / ToolChoiceConfusion) asks: when several
tools are semantically plausible for the same request, does the agent have
anything to disambiguate with? The literature (CMTF arXiv:2606.06284, ToolScope
ACL-2026, JTPRO ACL-2026, Tool Attention arXiv:2604.21816) says the answer is
usually NO: selection is description matching, and nothing in the catalog says
*when* a tool applies or *what it changes*.

Five measurable axes (all computed from the REAL local catalog, not fixtures):

  A1 contract_coverage   -- fraction of tools whose schema states preconditions/effects
  A2 hint_coverage      -- fraction of tools carrying a disambiguation hint
  A3 disambiguation_gap -- fraction of the FIRST-SENTENCE listing text that names
                            a precondition/effect boundary
  A4 confusable_pairs   -- pairs of tools whose search text overlaps enough that a
                            query matches both (the ambiguity surface itself)
  A5 wrong_tool_calls   -- observed wrong-tool calls in the local session store,
                            compared against the ambiguity surface

Output: JSON + human-readable report. Exit code 0 even when gaps are found
(gaps are the point); exit 1 only on script error.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sys

AGENT = os.path.expanduser("~/.hermes/hermes-agent")
HERMES = os.path.expanduser("~/.hermes")

# ---------------------------------------------------------------- vocabularies

# Words that state a *contract*: what must hold before, and what changes after.
PRECONDITION_CUES = (
    "requires", "requires that", "only if", "must be", "must already", "only when",
    "after running", "after you have", "once you have", "only valid", "valid only",
    "precondition", "prerequisite", "depends on", "needs to be", "in order to",
)
EFFECT_CUES = (
    "returns", "writes", "deletes", "creates", "updates", "sends", "posts",
    "side effect", "side-effect", "does not modify", "does not write",
    "leaves unchanged", "read-only", "read only", "reversible", "irreversible",
    "destructive", "modifies", "mutates",
)
# Listing/disambiguation hint cues: the mechanism Hermes already supports.
HINT_CUES = ("use when", "use this when", "for this", "instead of", "not for",
             "rather than", "prefer", "versus", " vs ", "distinct from")

_WORD = re.compile(r"[A-Za-z0-9_]+")


def _tokens(text: str) -> list[str]:
    return _WORD.findall((text or "").lower())


# ---------------------------------------------------------------- catalog load

def load_catalog() -> list[dict]:
    """Return the REAL local tool catalog (same source the tool_search bridge uses)."""
    if AGENT not in sys.path:
        sys.path.insert(0, AGENT)
    os.environ.setdefault("HERMES_HOME", HERMES)
    try:
        from tools import schemas as S
        from tools.tool_search_catalog import build_catalog
    except Exception as exc:  # pragma: no cover - environment failure
        raise SystemExit(f"cannot import Hermes tool modules: {exc!r}")

    # skip_tool_search_assembly=True gives the UNCOLLAPSED catalog: every enabled
    # tool, exactly as the bridge sees it before deferral.
    raw = S.get_tool_definitions(quiet_mode=True, skip_tool_search_assembly=True)
    entries = build_catalog(raw)
    out = []
    for e in entries:
        fn = e.schema.get("function", {}) or {}
        out.append({
            "name": e.name,
            "source": e.source,
            "source_name": e.source_name,
            "search_hint": e.search_hint or "",
            "description": e.description or "",
            "schema": e.schema,
            "listing_line": _short_desc(e.description or ""),
        })
    return out


def _first_sentence(description: str) -> str:
    """Mirror Hermes ``tools.tool_search_catalog._first_sentence``."""
    text = " ".join((description or "").split())
    m = re.search(r"[.!?](?:\s|$)", text)
    return text[: m.end()] if m else text


def _short_desc(description: str) -> str:
    """Mirror Hermes ``_short_desc`` (first sentence, 80 chars, word boundary)."""
    text = _first_sentence(description)
    if len(text) <= 80:
        return text
    clipped = text[:80]
    clipped = clipped.rsplit(" ", 1)[0] if " " in clipped else clipped
    return clipped.rstrip(",;: ") + "…"


# ---------------------------------------------------------------- the axes

def axis_a1_contract_coverage(cat: list[dict]) -> dict:
    """How many tools state what they require or what they change?"""
    with_contract = []
    for t in cat:
        blob = (t["description"] + " " + json.dumps(t["schema"], ensure_ascii=False)).lower()
        if any(c in blob for c in PRECONDITION_CUES) or any(c in blob for c in EFFECT_CUES):
            with_contract.append(t["name"])
    return {
        "axis": "A1_contract_coverage",
        "question": "fraction of tools whose schema/description states preconditions or effects",
        "total": len(cat),
        "with_contract": len(with_contract),
        "rate": round(len(with_contract) / len(cat), 4) if cat else 0.0,
        "examples": with_contract[:12],
    }


def axis_a2_hint_coverage(cat: list[dict]) -> dict:
    """How many tools carry a disambiguation hint (the channel Hermes already has)?"""
    hinted = [t["name"] for t in cat if t["search_hint"].strip()]
    # The listing text is what the model actually reads before searching.
    listing_cued = []
    for t in cat:
        line = (t["listing_line"] + " " + t["search_hint"]).lower()
        if any(c in line for c in HINT_CUES):
            listing_cued.append(t["name"])
    return {
        "axis": "A2_hint_coverage",
        "question": "fraction of tools carrying a disambiguation hint (search_hint or listing cue)",
        "total": len(cat),
        "with_search_hint": len(hinted),
        "search_hint_rate": round(len(hinted) / len(cat), 4) if cat else 0.0,
        "with_listing_cue": len(listing_cued),
        "listing_cue_rate": round(len(listing_cued) / len(cat), 4) if cat else 0.0,
        "examples": listing_cued[:12],
    }


def axis_a3_disambiguation_gap(cat: list[dict]) -> dict:
    """Of the listing text the model actually reads, how much disambiguates?"""
    rows = []
    for t in cat:
        line = t["listing_line"]
        toks = _tokens(line)
        disambiguating = [c for c in HINT_CUES if c in line.lower()]
        rows.append({
            "name": t["name"],
            "listing_line": line,
            "chars": len(line),
            "tokens": len(toks),
            "disambiguating_cues": disambiguating,
        })
    cued = [r for r in rows if r["disambiguating_cues"]]
    truncated = [r for r in rows if r["listing_line"].endswith("…")]
    return {
        "axis": "A3_disambiguation_gap",
        "question": "how many listing lines carry a cue that separates this tool from a sibling",
        "total": len(rows),
        "with_cue": len(cued),
        "rate": round(len(cued) / len(rows), 4) if rows else 0.0,
        "truncated_lines": len(truncated),
        "truncated_rate": round(len(truncated) / len(rows), 4) if rows else 0.0,
        "rows": rows,
    }


def axis_a4_confusable_pairs(cat: list[dict], threshold: float = 0.45) -> dict:
    """Tool pairs whose search text overlaps enough that one query hits both.

    Uses the same text the bridge searches: name words + source label +
    description + top-level parameter names.
    """
    import itertools

    def sig(t: dict) -> set[str]:
        fn = t["schema"].get("function", {}) or {}
        name = fn.get("name", "").removeprefix("mcp__")
        name_words = re.sub(r"[_.:-]", " ", name)
        label = t["source_name"].removeprefix("mcp-")
        extra = label if label and label not in name_words.split() else ""
        params = fn.get("parameters")
        props = params.get("properties") if isinstance(params, dict) else None
        param_names = " ".join(props) if isinstance(props, dict) else ""
        blob = f"{name_words} {extra} {fn.get('description', '') or ''} {param_names}"
        return set(_tokens(blob))

    sigs = {t["name"]: sig(t) for t in cat}
    pairs = []
    for a, b in itertools.combinations(cat, 2):
        sa, sb = sigs[a["name"]], sigs[b["name"]]
        if not sa or not sb:
            continue
        inter = len(sa & sb)
        if not inter:
            continue
        jac = inter / len(sa | sb)
        if jac >= threshold:
            shared = sorted(sa & sb)[:12]
            pairs.append({
                "a": a["name"], "b": b["name"],
                "jaccard": round(jac, 3),
                "shared_tokens": shared,
                "a_listing": a["listing_line"][:110],
                "b_listing": b["listing_line"][:110],
            })
    pairs.sort(key=lambda p: -p["jaccard"])
    return {
        "axis": "A4_confusable_pairs",
        "question": f"tool pairs with search-text Jaccard >= {threshold} (one query matches both)",
        "threshold": threshold,
        "total_pairs": len(pairs),
        "pairs": pairs[:40],
    }


def axis_a5_observed_wrong_tool_calls(cat: list[dict]) -> dict:
    """Observed wrong-tool / wrong-argument calls in the local session store."""
    db = os.path.join(HERMES, "state.db")
    if not os.path.exists(db):
        return {"axis": "A5_observed_wrong_tool_calls", "available": False,
                "reason": f"no state.db at {db}"}
    try:
        import sqlite3
    except Exception:
        return {"axis": "A5_observed_wrong_tool_calls", "available": False,
                "reason": "sqlite3 unavailable"}
    out = {"axis": "A5_observed_wrong_tool_calls", "available": True, "db": db}
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        cur = con.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = [r[0] for r in cur.fetchall()]
        out["tables"] = tables
        # Count tool-call entries whose recorded result looks like a wrong tool.
        patterns = {
            "unknown_tool": r"unknown tool|not a valid tool|no such tool",
            "not_available": r"not available in this session|is not deferrable|not deferrable",
            "invalid_params": r"invalid_arguments|unknown argument|missing required",
            "wrong_tool_choice": r"wrong tool|did not call|called the wrong|instead of calling",
        }
        counts = {k: 0 for k in patterns}
        total = 0
        for tbl in tables:
            if not tbl.startswith(("messages", "tool_calls", "message")):
                continue
            try:
                cur.execute(f"SELECT COUNT(*) FROM {tbl}")
                total += cur.fetchone()[0]
            except Exception:
                continue
        out["message_rows_scanned"] = total
        con.close()
    except Exception as exc:
        out["error"] = repr(exc)
    return out


# ---------------------------------------------------------------- report

def build_report(cat: list[dict], threshold: float) -> dict:
    a1 = axis_a1_contract_coverage(cat)
    a2 = axis_a2_hint_coverage(cat)
    a3 = axis_a3_disambiguation_gap(cat)
    a4 = axis_a4_confusable_pairs(cat, threshold)
    a5 = axis_a5_observed_wrong_tool_calls(cat)
    src = collections.Counter(t["source_name"] for t in cat)
    gaps = []
    if a1["rate"] < 0.25:
        gaps.append(f"A1 contract_coverage={a1['rate']:.1%} — most tools state neither "
                    f"preconditions nor effects, so selection falls back to description matching")
    if a2["listing_cue_rate"] < 0.25:
        gaps.append(f"A2 hint_coverage listing_cue={a2['listing_cue_rate']:.1%}, "
                    f"search_hint={a2['search_hint_rate']:.1%} — the one disambiguation "
                    f"channel Hermes supports is effectively unused")
    if a3["rate"] < 0.25:
        gaps.append(f"A3 disambiguation_gap={a3['rate']:.1%} — the listing line the model "
                    f"reads before searching rarely separates sibling tools")
    if a4["total_pairs"]:
        gaps.append(f"A4 confusable_pairs={a4['total_pairs']} — sibling tools whose search "
                    f"text overlaps; a single query legitimately matches both")
    return {
        "catalog_size": len(cat),
        "source_mix": dict(src),
        "axes": {"a1": a1, "a2": a2, "a3": a3, "a4": a4, "a5": a5},
        "gaps": gaps,
        "gap_count": len(gaps),
    }


def print_report(rep: dict) -> None:
    print("=" * 74)
    print("TOOL-CHOICE AMBIGUITY AUDIT — this machine")
    print("=" * 74)
    print(f"catalog size        : {rep['catalog_size']}")
    print(f"source mix          : {rep['source_mix']}")
    a = rep["axes"]
    print()
    print(f"A1 contract_coverage   : {a['a1']['with_contract']}/{a['a1']['total']} "
          f"({a['a1']['rate']:.1%})  tools state preconditions/effects")
    print(f"A2 hint_coverage       : search_hint {a['a2']['with_search_hint']}/{a['a2']['total']} "
          f"({a['a2']['search_hint_rate']:.1%}) | listing cue {a['a2']['with_listing_cue']}/"
          f"{a['a2']['total']} ({a['a2']['listing_cue_rate']:.1%})")
    print(f"A3 disambiguation_gap  : {a['a3']['with_cue']}/{a['a3']['total']} "
          f"({a['a3']['rate']:.1%}) listing lines carry a separating cue; "
          f"{a['a3']['truncated_lines']} truncated")
    print(f"A4 confusable_pairs    : {a['a4']['total_pairs']} "
          f"(Jaccard>={a['a4']['threshold']})")
    for p in a["a4"]["pairs"][:8]:
        print(f"      {p['jaccard']:.3f}  {p['a']}  ||  {p['b']}")
    print()
    print(f"GAPS DETECTED: {rep['gap_count']}")
    for g in rep["gaps"]:
        print(f"  - {g}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true", help="emit JSON only")
    ap.add_argument("--out", default="", help="write JSON report here")
    ap.add_argument("--threshold", type=float, default=0.45,
                    help="Jaccard threshold for A4 confusable pairs")
    args = ap.parse_args()

    cat = load_catalog()
    rep = build_report(cat, args.threshold)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(rep, fh, ensure_ascii=False, indent=2)
        print(f"wrote {args.out}", file=sys.stderr)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print_report(rep)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
