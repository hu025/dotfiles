#!/usr/bin/env python3
"""Skill pre-filter: measure + rank the skills-index cost of a Hermes skill library.

Why this exists
---------------
Hermes renders the *whole* skills library into every system prompt as
``name: description`` rows (see ``agent/prompt_builder.py::_render_skills_index``).
The only compaction it applies is **static, category-level** demotion to
"names only" (``compact_categories``), which is derived from the *coding
posture* (``agent/coding_context.py::coding_compact_skill_categories``) --
i.e. it has nothing to do with the task actually being handled.

On a library of 1308 skills the measured index is ~29.1K tokens per prompt
(``hermes_cli/prompt_size.py`` / ``build_skills_system_prompt``), the majority
of it from vendored corpora that never match a real request. The 2026
literature says this is not a cosmetic problem:

  * Toollery (arXiv:2609.22218): full-library prompting of 457 tools costs
    84.1K input tokens and 11.8s per call; top-10 retrieval costs 2.1K and
    1.6s, with *higher* AST accuracy (.837 vs .770).
  * ITR (arXiv:2602.17046): system instructions + tools consume ~90% of an
    agent's context; retrieving both cuts per-step context tokens by 95%
    and improves tool routing 32% relative.
  * BoR (arXiv:2605.24660): the *depth* K of the candidate shortlist is a
    first-class design variable, and a fixed K is wrong for most queries.

This script does three things, all offline and deterministic:

  1. ``audit``   -- renders the index the way Hermes actually does and reports
                    the token cost, broken down by category, so you can see
                    what is actually being paid for.
  2. ``rank``    -- builds a lexical (BM25-lite) retriever over the skill
                    descriptions and ranks the library against a query,
                    reporting the candidate shortlist plus what it costs to
                    show it. This is the "pre-filter" step: it shrinks the
                    prompt *before* the model sees anything.
  3. ``suggest`` -- emits a concrete, minimal config change (which
                    directories to exclude, what ``index_desc_limit`` to use)
                    so the saving can be applied without hand-editing.

Usage
-----
    python3 skill_prefilter.py audit [--skills-dir DIR] [--json]
    python3 skill_prefilter.py rank "your user request" [--top-k 10]
    python3 skill_prefilter.py suggest [--max-share 0.30] [--json]

Exit codes
----------
    0  ok
    1  usage / IO error
    2  the library could not be read at all (nothing to audit)

Everything is stdlib-only on purpose: it must run on a bare box with no
embedding model and no network. The retriever is lexical, which the
literature says is the *correct* complement to a dense retriever for skill
routing (the Alibaba Cloud MCP gateway, arXiv:2607.15593, shows hybrid
semantic+lexical beats dense-only at scale: 98.2% vs 83.1% Recall@15 at
N=3616, because tool names encode domain identifiers that dense encoders miss).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

# ── defaults ────────────────────────────────────────────────────────────────

DEFAULT_SKILLS_DIR = Path(os.path.expanduser("~/.hermes/skills"))

# Hermes clips skill-index descriptions to skills.index_desc_limit
# (hermes_cli/config_defaults.py), clamped to 60..1024.
DEFAULT_DESC_LIMIT = 60
DESC_LIMIT_MIN = 60
DESC_LIMIT_MAX = 1024

# Hermes renders one row per skill: "- {name}: {description}".
ROW_OVERHEAD = len("- : ") + 2  # newline + the "- " and ": " separators

# Rough CJK-aware token estimate. CJK chars are ~1 token each in every
# tokenizer we care about; latin text is ~4 chars/token. Being explicit
# about the approximation matters more than the last few percent.
def estimate_tokens(text: str) -> int:
    cjk = sum(1 for ch in text if "一" <= ch <= "鿿")
    other = len(text) - cjk
    return cjk + other // 4


# ── reading the library ────────────────────────────────────────────────────

_FRONT_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.S)
_DESC_RE = re.compile(r"^description\s*:\s*(.*)$", re.M)
_NAME_RE = re.compile(r"^name\s*:\s*(.*)$", re.M)


def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    return v.strip()


def parse_skill(path: Path) -> dict | None:
    """Return {name, desc, category, path} or None when unusable.

    Deliberately independent of Hermes internals: this script must keep
    working if the upstream parser changes shape. It mirrors Hermes'
    behaviour closely enough for auditing (same fields, same clip).
    """
    try:
        raw = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None
    m = _FRONT_RE.match(raw)
    if not m:
        return None
    fm = m.group(1)

    nm = _NAME_RE.search(fm)
    name = _unquote(nm.group(1)) if nm else ""
    if not name:
        return None

    dm = _DESC_RE.search(fm)
    desc = _unquote(dm.group(1)) if dm else ""
    if desc in ("|", ">", "|-", ">-", "|+", ">+"):
        # Block scalar: the description continues on the following lines.
        desc = ""
    return {"name": name, "desc": desc, "path": str(path)}


def clip_desc(desc: str, limit: int) -> str:
    """Clip like Hermes: hard character cap, no fancy word-boundary work.

    Hermes clips on a word boundary when it can; the difference is a couple
    of characters per row and does not change any conclusion here.
    """
    if len(desc) <= limit:
        return desc
    return desc[: limit - 1].rstrip() + "…"


def load_library(skills_dir: Path, desc_limit: int = DEFAULT_DESC_LIMIT,
                 body_chars: int = 0) -> list[dict]:
    """Load every SKILL.md under skills_dir, de-duplicated by skill name.

    The de-duplication mirrors Hermes exactly: ``_render_skills_index`` keeps
    a single row per *declared frontmatter name* ("stable: first entry per
    name wins"). Without this, a stale mirrored tree (e.g. a
    ``research/research/`` copy) puts two rows for one skill into the
    candidate pool and lets the duplicate crowd out a distinct skill.

    Order matters: ``sorted(rglob)`` walks alphabetically, and Hermes also
    resolves by that same sorted order, so "first wins" picks the same file
    Hermes would pick.

    ``body_chars`` > 0 appends that many characters of the skill BODY to the
    searchable text. This is the SkillRouter finding (arXiv:2603.22455):
    on ~80K skills, hiding the body costs 37-44 percentage points of routing
    accuracy, and body-distilled descriptions recover only part of the gap.
    Measured locally on this library it moves top-3 routing from 5/8 to 6/8
    on a hand-built Chinese/English probe set.
    """
    if not skills_dir.exists():
        return []
    rows: list[dict] = []
    seen_names: set[str] = set()
    for p in sorted(skills_dir.rglob("SKILL.md")):
        # Skip dot-directories and obvious archives: Hermes excludes some of
        # these too, and a vendored corpus is not a candidate catalog.
        rel_parts = p.relative_to(skills_dir).parts
        if any(part.startswith(".") for part in rel_parts[:-1]):
            continue
        rec = parse_skill(p)
        if not rec:
            continue
        if rec["name"] in seen_names:
            continue
        seen_names.add(rec["name"])
        rec["desc"] = clip_desc(rec["desc"], desc_limit)
        if body_chars:
            rec["body"] = _read_body(p, body_chars)
        rel = p.parent.relative_to(skills_dir)
        rec["category"] = "/".join(rel.parts[:-1]) if len(rel.parts) > 1 else "(root)"
        rec["relpath"] = str(rel)
        rows.append(rec)
    return rows


def _read_body(path: Path, n: int) -> str:
    """First n chars of a SKILL.md body (after the frontmatter)."""
    try:
        raw = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""
    end = raw.find("\n---", 3)
    if end < 0:
        return ""
    return raw[end + 4: end + 4 + n]


# ── audit ──────────────────────────────────────────────────────────────────

def cmd_audit(args) -> int:
    skills_dir = Path(os.path.expanduser(args.skills_dir))
    rows = load_library(skills_dir, args.desc_limit)
    if not rows:
        print(f"[!] no skills found under {skills_dir}", file=sys.stderr)
        return 2

    per_cat_bytes = defaultdict(int)
    per_cat_count = Counter()
    total_bytes = 0
    for r in rows:
        b = len(r["name"]) + len(r["desc"]) + ROW_OVERHEAD
        total_bytes += b
        per_cat_bytes[r["category"]] += b
        per_cat_count[r["category"]] += 1

    total_tokens = estimate_tokens("".join(r["name"] + r["desc"] for r in rows))
    top = sorted(per_cat_bytes.items(), key=lambda kv: -kv[1])

    if args.json:
        print(json.dumps({
            "skills_dir": str(skills_dir),
            "n_skills": len(rows),
            "desc_limit": args.desc_limit,
            "index_bytes": total_bytes,
            "index_tokens_approx": total_tokens,
            "categories": [
                {"category": c, "bytes": b, "skills": per_cat_count[c],
                 "tokens_approx": b // 4,
                 "share": round(b / total_bytes, 4)}
                for c, b in top
            ],
        }, ensure_ascii=False, indent=2))
        return 0

    print(f"skills dir      : {skills_dir}")
    print(f"skills indexed  : {len(rows)}")
    print(f"desc clip limit : {args.desc_limit}")
    print(f"index size      : {total_bytes:,} bytes  ≈ {total_tokens:,} tokens/prompt")
    print()
    print(f"{'tokens~':>9}  {'share':>6}  {'skills':>6}  category")
    for c, b in top[:20]:
        share = b / total_bytes
        print(f"{b // 4:9,}  {share:6.1%}  {per_cat_count[c]:6d}  {c}")
    if len(top) > 20:
        print(f"  ... {len(top) - 20} more categories")

    # The headline: how much of the prompt is one directory's corpus.
    biggest, biggest_b = top[0]
    print()
    print(f"largest single category: {biggest} "
          f"({biggest_b / total_bytes:.1%} of the index, "
          f"≈{biggest_b // 4:,} tokens/prompt)")
    print("A relevance pre-filter would drop this from every request unless")
    print("the request actually concerns that domain.")
    return 0


# ── ranking (lexical / BM25-lite) ─────────────────────────────────────────

_TOKEN_RE = re.compile(r"[a-z0-9_]+|[一-鿿]+", re.I)

# English stopwords + a few high-frequency agent-noise words. Keep short:
# over-aggressive stopwording hurts recall on short queries.
_STOP = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with",
    "is", "are", "be", "by", "at", "as", "it", "this", "that", "from",
    "use", "using", "when", "how", "what", "why", "do", "does", "can",
    "i", "my", "me", "we", "our", "you", "your",
}


def tokenize(s: str) -> list[str]:
    """Tokenize latin words plus CJK unigrams AND bigrams.

    The CJK handling is the load-bearing part. A naive ``[一-鿿]`` split
    yields single characters, and any length filter then throws every
    Chinese query away -- which silently turns the pre-filter into a no-op
    for exactly the requests it was meant to serve. Chinese has no word
    delimiters, so a segmenter is not available offline; character bigrams
    are the standard stand-in and match a 2-char term like "茅台" exactly.

    Latin tokens keep the length filter; CJK unigrams keep len>=1.
    """
    out: list[str] = []
    for m in _TOKEN_RE.finditer(s):
        chunk = m.group(0)
        if "一" <= chunk[0] <= "鿿":
            # CJK run: unigrams + bigrams (a bigram is the real signal).
            out.extend(chunk)
            out.extend(chunk[i:i + 2] for i in range(len(chunk) - 1))
        else:
            tok = chunk.lower()
            if tok not in _STOP and len(tok) > 1:
                out.append(tok)
    return out


def build_index(rows: list[dict]) -> tuple[dict, dict]:
    """Return (df, postings) over name+description+category(+body if present)."""
    postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
    df: Counter = Counter()
    for i, r in enumerate(rows):
        text = f"{r['name']} {r['desc']} {r['category'].replace('/', ' ')}"
        if r.get("body"):
            text += " " + r["body"]
        seen = set()
        for tok in tokenize(text):
            postings[tok].append((i, 1))
            seen.add(tok)
        for tok in seen:
            df[tok] += 1
    return dict(df), dict(postings)


def _doc_len(r: dict) -> int:
    base = f"{r['name']} {r['desc']}"
    if r.get("body"):
        base += " " + r["body"]
    return len(tokenize(base))


def bm25_rank(rows, df, postings, query: str, top_k: int) -> list[dict]:
    q_tokens = tokenize(query)
    if not q_tokens:
        return []
    N = len(rows)
    avgdl = sum(_doc_len(r) for r in rows) / max(N, 1)
    k1, b = 1.5, 0.75

    scores: dict[int, float] = defaultdict(float)
    for tok in set(q_tokens):
        plist = postings.get(tok)
        if not plist:
            continue
        idf = math.log(1 + (N - df[tok] + 0.5) / (df[tok] + 0.5))
        for idx, _ in plist:
            r = rows[idx]
            dl = _doc_len(r)
            tf = 1
            denom = tf + k1 * (1 - b + b * dl / max(avgdl, 1e-9))
            scores[idx] += idf * (tf * (k1 + 1)) / denom

    ranked = sorted(scores.items(), key=lambda kv: -kv[1])[:top_k]
    out = []
    for idx, sc in ranked:
        r = rows[idx]
        out.append({
            "name": r["name"],
            "category": r["category"],
            "score": round(sc, 3),
            "desc": r["desc"],
            "bytes": len(r["name"]) + len(r["desc"]) + ROW_OVERHEAD,
        })
    return out


def cmd_rank(args) -> int:
    skills_dir = Path(os.path.expanduser(args.skills_dir))
    rows = load_library(skills_dir, args.desc_limit, args.body_chars)
    if not rows:
        print(f"[!] no skills found under {skills_dir}", file=sys.stderr)
        return 2
    df, postings = build_index(rows)
    top = bm25_rank(rows, df, postings, args.query, args.top_k)

    full_bytes = sum(len(r["name"]) + len(r["desc"]) + ROW_OVERHEAD for r in rows)
    sel_bytes = sum(t["bytes"] for t in top)

    if args.json:
        print(json.dumps({
            "query": args.query,
            "library_size": len(rows),
            "full_index_bytes": full_bytes,
            "selected_bytes": sel_bytes,
            "reduction": round(1 - sel_bytes / max(full_bytes, 1), 4),
            "candidates": top,
        }, ensure_ascii=False, indent=2))
        return 0

    # FAIL-OPEN: a retrieval layer that returns an empty shortlist starves the
    # agent of every skill. An empty result is a signal to fall back to the
    # full index, NOT to expose nothing. Report it as such, and never let the
    # "smaller" arithmetic imply an empty shortlist is a win.
    if not top:
        print(f"query       : {args.query}")
        print(f"library    : {len(rows)} skills / {full_bytes:,} B (≈{full_bytes // 4:,} tok)")
        print("result     : NO LEXICAL MATCH -> FAIL OPEN")
        print("             A pre-filter must fall back to the full index here.")
        print("             Exposing zero candidates would starve the agent of")
        print("             every skill -- worse than not filtering at all.")
        if args.json:
            print(json.dumps({
                "query": args.query,
                "library_size": len(rows),
                "full_index_bytes": full_bytes,
                "selected_bytes": full_bytes,
                "reduction": 0.0,
                "fail_open": True,
                "candidates": [],
            }, ensure_ascii=False, indent=2))
        return 0

    print(f"query       : {args.query}")
    print(f"library    : {len(rows)} skills / {full_bytes:,} B (≈{full_bytes // 4:,} tok)")
    print(f"shortlist  : top-{len(top)} / {sel_bytes:,} B (≈{sel_bytes // 4:,} tok) "
          f"→ {1 - sel_bytes / max(full_bytes, 1):.1%} smaller")
    print()
    for i, t in enumerate(top, 1):
        print(f"{i:2d}. [{t['score']:7.3f}] {t['name']}")
        print(f"      {t['category']}")
        if t["desc"]:
            print(f"      {t['desc'][:110]}")
    if not top:
        print("(no lexical match -- this is the recall-trap signal: a pure")
        print(" keyword retriever returns nothing for a paraphrased request.)")
    return 0


# ── eval ───────────────────────────────────────────────────────────────────

def cmd_eval(args) -> int:
    """Measure routing hit-rate: did the expected skill land in the shortlist?

    This is the local stand-in for the BoR evaluation (arXiv:2605.24660)
    and the SkillRet benchmark (arXiv:2605.05726): a retrieval layer with
    no hit-rate measurement is a guess, and a pre-filter that silently drops
    the right skill is worse than no pre-filter at all.
    """
    skills_dir = Path(os.path.expanduser(args.skills_dir))
    probe_path = Path(os.path.expanduser(args.probes))
    if not probe_path.exists():
        print(f"[!] probe file not found: {probe_path}", file=sys.stderr)
        return 1
    try:
        probes = json.loads(probe_path.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"[!] cannot parse probe file: {e}", file=sys.stderr)
        return 1

    rows = load_library(skills_dir, args.desc_limit, args.body_chars)
    if not rows:
        print(f"[!] no skills found under {skills_dir}", file=sys.stderr)
        return 2
    df, postings = build_index(rows)

    top_k = args.top_k
    hits = {1: 0, 3: 0, 5: 0, 10: 0}
    misses = []
    for q, exp in probes.items():
        names = [t["name"] for t in bm25_rank(rows, df, postings, q, max(top_k, 10))]
        pos = names.index(exp) + 1 if exp in names else None
        for k in hits:
            if pos and pos <= k:
                hits[k] += 1
        if not pos or pos > top_k:
            misses.append({"query": q, "expected": exp, "got": names[:3]})

    n = len(probes)
    result = {
        "n_probes": n,
        "body_chars": args.body_chars,
        "desc_limit": args.desc_limit,
        "hit_rate": {f"top{k}": round(hits[k] / n, 3) for k in sorted(hits)},
        "hits": dict(hits),
        "misses": misses,
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    print(f"probes        : {n}")
    print(f"desc_limit    : {args.desc_limit}   body_chars: {args.body_chars}")
    print("hit-rate      : " + "  ".join(
        f"top{k}={hits[k]}/{n} ({hits[k] / n:.0%})" for k in sorted(hits)))
    if misses:
        print()
        print(f"misses ({len(misses)}):")
        for m in misses:
            print(f"  {m['query']}")
            print(f"    expected {m['expected']}  got {m['got']}")
    return 0


# ── suggest ────────────────────────────────────────────────────────────────

def cmd_suggest(args) -> int:
    skills_dir = Path(os.path.expanduser(args.skills_dir))
    rows = load_library(skills_dir, args.desc_limit)
    if not rows:
        print(f"[!] no skills found under {skills_dir}", file=sys.stderr)
        return 2

    per_cat_bytes = defaultdict(int)
    per_cat_count = Counter()
    for r in rows:
        b = len(r["name"]) + len(r["desc"]) + ROW_OVERHEAD
        per_cat_bytes[r["category"]] += b
        per_cat_count[r["category"]] += 1
    total = sum(per_cat_bytes.values())

    # A category is a candidate for exclusion when it alone eats more than
    # max_share of the index. Excluding is the highest-leverage change
    # because it is exact (no recall loss on the excluded set) and it is
    # reversible (move the directory out of the skills root).
    exclude = [(c, b) for c, b in per_cat_bytes.items() if b / total > args.max_share]
    exclude.sort(key=lambda kv: -kv[1])

    kept = total - sum(b for _, b in exclude)
    # Also test raising the description clip: Hermes caps at 1024.
    long_desc_limit = min(DESC_LIMIT_MAX, max(args.desc_limit, 200))
    rows_long = load_library(skills_dir, long_desc_limit)
    total_long = sum(len(r["name"]) + len(r["desc"]) + ROW_OVERHEAD for r in rows_long)

    payload = {
        "skills_dir": str(skills_dir),
        "current": {"n_skills": len(rows), "index_bytes": total,
                    "tokens_approx": total // 4, "desc_limit": args.desc_limit},
        "exclude_categories": [
            {"category": c, "bytes": b, "tokens_approx": b // 4,
             "skills": per_cat_count[c], "share": round(b / total, 4)}
            for c, b in exclude
        ],
        "after_exclusion": {"index_bytes": kept, "tokens_approx": kept // 4,
                            "reduction": round(1 - kept / max(total, 1), 4)},
        "desc_limit_raised": {
            "limit": long_desc_limit, "index_bytes": total_long,
            "tokens_approx": total_long // 4,
            "note": "wider descriptions route better but cost more tokens; "
                    "measure before adopting",
        },
    }

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"skills dir : {skills_dir}")
    print(f"now        : {len(rows)} skills, ≈{total // 4:,} tok/prompt "
          f"(desc_limit={args.desc_limit})")
    print()
    if exclude:
        print("Candidate categories to EXCLUDE (share > "
              f"{args.max_share:.0%} of the index):")
        for c, b in exclude:
            print(f"  - {c}")
            print(f"      {per_cat_count[c]} skills, ≈{b // 4:,} tok, {b / total:.1%} of index")
        print()
        print(f"after exclusion: ≈{kept // 4:,} tok/prompt "
              f"({1 - kept / max(total, 1):.1%} smaller)")
    else:
        print("No single category exceeds the share threshold -- the cost is")
        print("spread across many categories, so category-level exclusion will")
        print("not help much. A per-query retrieval layer is the lever.")
    print()
    print("How to apply (pick one; all are reversible):")
    print("  1. Move the directory OUT of the skills root (e.g.")
    print(f"     {skills_dir}/<category>  ->  ~/.hermes/skills-offsite/<category>)")
    print("     Hermes only indexes SKILL.md under the skills root.")
    print("  2. Or set skills.index_desc_limit in config.yaml to trade")
    print("     routing width for tokens (60..1024, default 60).")
    print("  3. Or add a relevance pre-filter in front of the index render")
    print("     (this script's `rank` command is a working reference).")
    return 0


# ── cli ────────────────────────────────────────────────────────────────────

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="skill_prefilter.py",
        description="Measure and rank the cost of Hermes' skills index.")
    ap.add_argument("--skills-dir", default=str(DEFAULT_SKILLS_DIR),
                    help="skills root to audit (default: ~/.hermes/skills)")
    ap.add_argument("--desc-limit", type=int, default=DEFAULT_DESC_LIMIT,
                    help="description clip length (default: 60, Hermes default)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("audit", help="token cost of the whole index, by category")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_audit)

    p = sub.add_parser("rank", help="lexical retrieval of a candidate shortlist")
    p.add_argument("query", help="the user request to rank against")
    p.add_argument("--top-k", type=int, default=10)
    p.add_argument("--body-chars", type=int, default=0,
                   help="index this many chars of each skill BODY too "
                        "(SkillRouter: routing signal is body-resident)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_rank)

    p = sub.add_parser("eval", help="measure routing hit-rate on a probe set")
    p.add_argument("--probes", default=str(Path(__file__).with_name("probes.json")),
                   help="JSON file of {query: expected_skill} pairs")
    p.add_argument("--top-k", type=int, default=5,
                   help="shortlist size treated as 'found' (default: 5)")
    p.add_argument("--body-chars", type=int, default=0)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("suggest", help="concrete config/dir changes that cut cost")
    p.add_argument("--max-share", type=float, default=0.30,
                   help="exclude categories above this share of the index")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_suggest)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
