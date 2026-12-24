#!/usr/bin/env python3
"""Agent memory conflict / supersession audit for flat §-delimited memory stores.

WHY THIS EXISTS
---------------
Hermes stores long-term memory as a FLAT list of entries separated by a line
containing only ``§`` (see hermes-agent/tools/memory_tool_store.py,
``ENTRY_DELIMITER = "\\n§\\n"``).  The write API is add / replace / patch /
remove.  There is no validity field, no supersession pointer, and no
conflict detection: a new entry that contradicts an old one simply sits next
to it, and BOTH stay in the system prompt forever.

That is exactly the architecture the 2026 memory-consistency literature
identifies as the failure mode:

* ``Don't Ask the LLM to Track Freshness`` (arXiv:2606.01435) — every
  published memory system underperforms a deterministic ``max(timestamp)``
  resolver on fact consolidation.  The bottleneck is *assembly*
  (post-retrieval aggregation), not storage.
* ``Validity Is Not Visibility`` (EMNLP 2026, MEMFSM, arXiv/ACL 2026.emnlp-main.260)
  — validity (is it still true?) and visibility (should it be surfaced?)
  are orthogonal decisions; collapsing them into one scalar is provably
  insufficient (Proposition 1).
* ``Governed Shared Memory`` (arXiv:2606.24535) — append-only stores without
  explicit supersession semantics let outdated/contradictory memories persist
  indefinitely.
* ``Memory of Memory`` (arXiv:2609.25054) — write-time commit + retained
  displaced value ("supersede, never delete").

DESIGN OF THIS SCRIPT
---------------------
The papers' consistent finding is that the LLM should do *candidate
extraction* and deterministic code should do *aggregation*.  This script
implements the aggregation half:

  * It NEVER calls an LLM.
  * Every CONFIRMED finding is produced by exact string / label matching, so
    it is reproducible and auditable.
  * Heuristic findings are labelled CANDIDATE and are never auto-actioned.

WHAT IT CHECKS
--------------
  C1  VALIDITY_AXIS_MISSING   store has no validity/supersession state markers
  C2  CONTRADICTION_SAME_STORE two claims, same key, different value, compatible intent
  C3  CONTRADICTION_CROSS_STORE same key, different value, across two stores
  C4  SUPERSESSION_CANDIDATE   CURRENT vs HISTORICAL intent on one key (a legit
                               update pattern that still needs a supersession
                               marker so the history stays reachable)
  C5  INVALIDATION_ORPHAN      an entry marks something dead (已删除/已失效/...)
                               but no entry records the replacement
  C6  STALE_DATED              entry carries an as-of date older than --max-age-days
  C7  STALE_CONFIRMED          --verify needle present in an entry but the store's
                               current value differs (ground truth injection)

MEMFSM INTENT RULE
------------------
A CURRENT claim and a HISTORICAL claim about the same key are NOT a
contradiction — that is the legitimate "value was updated" shape.  Flagging
them as contradictions would be the single-scalar mistake MEMFSM Proposition 1
warns about.  They are reported separately as SUPERSESSION_CANDIDATE.

EXIT CODES
----------
  0  no CONFIRMED finding
  1  at least one CONFIRMED finding
  2  usage / input error
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from datetime import date, datetime

ENTRY_DELIMITER = "\n§\n"

# --------------------------------------------------------------------------
# intent vocabulary
# --------------------------------------------------------------------------

CURRENT_CUES = ("当前", "现在", "目前", "现行", "最新", "现为", "今日", "当下",
                "current", "currently", "now", "latest", "today")
HISTORICAL_CUES = ("历史", "之前", "曾经", " formerly", "previously", "旧版", "早期",
                   "原先", "以前", "过去", "曾", "旧")
INVALIDATION_CUES = ("已删除", "已失效", "已作废", "已废弃", "已停用", "已下线",
                     "已移除", "已关闭", "已撤销", "已硬删", "不再使用", "已终止",
                     "彻底删除", "永久删除", "已废止", "废止", "已下架", "下架",
                     "关停", "已关停", "不可恢复",
                     "deleted", "removed", "deprecated", "retired", "revoked")

# a supersession LINK (not merely a state marker): the store records which
# value replaced which.  Presence in the same entry as a claim means the pair
# is already linked and must NOT be reported as an unlinked supersession.
SUPERSESSION_LINK_MARKERS = ("supersede", "supersedes", "superseded",
                              "已取代", "被取代", "取代为", "替换为", "取代旧值")

# validity / supersession state markers -- presence of ANY means the store
# carries a validity axis (C1 passes).
# ASCII markers must match on a WORD BOUNDARY: a bare substring test made
# MEMORY.md pass C1 because "ACTIVE" occurred inside an unrelated word.
STATE_MARKERS = (
    "supersede", "superseded", "supersedes", "superseded_by", "supersedes_id",
    "valid_from", "valid_to", "active_frontier", "provenance",
    "SUPERSEDED", "EXPIRED", "ARCHIVED", "ACTIVE",
    "已取代", "已覆盖", "被取代", "取代旧值", "历史值", "旧值", "生效日期", "失效日期",
)

# cues that an entry is DOCUMENTING an absence/brokenness.  Such an entry is
# not stale -- it correctly reports that the thing is gone -- so a ground-truth
# "current value" check must not flag it.
#
# "无" must NOT be a bare substring: it occurs inside 无法/无关/无论, which
# mean "cannot"/"unrelated"/"regardless", NOT "does not exist".  That bug
# silently suppressed a REAL stale-version finding on this machine.
ABSENCE_CUES = ("断链", "缺失", "不存在", "已删除", "已移除", "没有", "不可用",
                "missing", "broken", "absent", "not found", "removed", "deleted",
                "已失效")
# bare "无" only counts when it stands alone (not part of 无法/无关/无论/无穷...)
_ABSENCE_CJK_BARE = re.compile(r"(?<![不无莫勿])无(?![关法论穷穷限束谓])")


def documents_absence(text: str) -> bool:
    low = text.lower()
    if any(c in low for c in ABSENCE_CUES):
        return True
    return bool(_ABSENCE_CJK_BARE.search(text))


def has_state_marker(blob: str) -> list[str]:
    """Which validity/supersession markers does *blob* carry?

    ASCII markers need a word boundary; CJK markers are plain substrings.
    """
    found = []
    for m in STATE_MARKERS:
        if re.search(r"[A-Za-z]", m):
            if re.search(r"(?<![A-Za-z0-9_])" + re.escape(m) + r"(?![A-Za-z0-9_])",
                         blob, re.IGNORECASE):
                found.append(m)
        elif m in blob:
            found.append(m)
    return found

# keys that legitimately change over time -> their CURRENT/HISTORICAL split is
# expected and should not be treated as a hard contradiction
VOLATILE_KEY_HINTS = ("版本", "version", "当前模型", "主模型", "默认模型", "默认",
                      "当前", "现状", "状态", "路径", "端口", "版本号", "port", "path")

DATE_RE = re.compile(r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})")
VERSION_RE = re.compile(r"v?\d+\.\d+(?:\.\d+)?")

# label-style claim: "主模型：xxx"  /  "Hermes版本：**当前 v1.0.7**"
LABEL_RE = re.compile(r"^[ \t>*#`\-]{0,6}([^\n：:=]{2,32})[：:][ \t]*(.+)$")
LABEL_EQ_RE = re.compile(r"^[ \t>*#`\-]{0,6}([^\n：:=]{2,32})=[ \t]*(.+)$")
# inline "当前X是Y" / "现在X为Y"
CURRENT_INLINE_RE = re.compile(
    r"(?:当前|现在|目前|现行|现为)[ \t]*(?P<k>[^\s，。；、,;]{1,24}?)"
    r"(?:是|为|=|：|:)[ \t]*(?P<v>[^\s，。；、,;]{1,60})"
)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def normalize_key(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    s = s.replace("**", "").replace("*", "").replace("`", "")
    # drop parenthetical / bracketed annotations so "用户偏好（2026-09-21 更新）"
    # and "用户偏好" resolve to the SAME key.  A date-stamped label is the same
    # category, not a different one.
    s = re.sub(r"[（(\[【][^）)\]】]*[）)\]】]", "", s)
    s = re.sub(r"\s+", "", s)
    s = s.strip("：:，,。.、；;（）()【】[]\"'“”‘’")
    return s.lower()


def normalize_value(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    s = s.replace("**", "").replace("*", "").replace("`", "")
    s = re.sub(r"\s+", " ", s).strip()
    s = s.strip("。.，,；;、")
    return s.lower()


def detect_intent(text: str) -> str:
    """CURRENT / HISTORICAL / UNKNOWN -- UNKNOWN is compatible with both."""
    low = text.lower()
    has_cur = any(c in low for c in CURRENT_CUES)
    has_hist = any(c in low for c in HISTORICAL_CUES)
    if has_cur and not has_hist:
        return "CURRENT"
    if has_hist and not has_cur:
        return "HISTORICAL"
    if has_cur and has_hist:
        # both cues: the more specific (nearest to the claim) wins -- fall back
        # to CURRENT because "历史" is far more common as boilerplate prose.
        return "CURRENT"
    return "UNKNOWN"


def parse_entries(raw: str) -> list[str]:
    """Split a §-delimited store into entries.

    Mirrors hermes-agent/tools/memory_tool_store.py::_read_file semantics:
    newline-normalised, stripped, order-preserving, first-occurrence dedupe.
    """
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    parts = text.split(ENTRY_DELIMITER) if ENTRY_DELIMITER in text else text.split("\n§\n")
    out: list[str] = []
    seen: set[str] = set()
    for p in parts:
        p = p.strip()
        if not p:
            continue
        k = normalize_key(p)
        if k in seen:          # duplicate entry -> drop, do not inflate counts
            continue
        seen.add(k)
        out.append(p)
    return out


def extract_claims(entry: str) -> list[dict]:
    """Pull structured (key, value, intent) claims out of one entry."""
    claims: list[dict] = []
    lines = entry.split("\n")
    for ln in lines:
        m = LABEL_RE.match(ln)
        if m:
            k, v = m.group(1), m.group(2)
            if k.strip() and v.strip():
                claims.append({"key": normalize_key(k), "raw_key": k.strip(),
                               "value": normalize_value(v), "raw_value": v.strip(),
                               "intent": detect_intent(ln), "form": "LABEL",
                               "line": ln.strip()[:160]})
            continue
        m = LABEL_EQ_RE.match(ln)
        if m:
            k, v = m.group(1), m.group(2)
            if k.strip() and v.strip():
                claims.append({"key": normalize_key(k), "raw_key": k.strip(),
                               "value": normalize_value(v), "raw_value": v.strip(),
                               "intent": detect_intent(ln), "form": "LABEL_EQ",
                               "line": ln.strip()[:160]})
            continue
        for m2 in CURRENT_INLINE_RE.finditer(ln):
            claims.append({"key": normalize_key(m2.group("k")),
                           "raw_key": m2.group("k").strip(),
                           "value": normalize_value(m2.group("v")),
                           "raw_value": m2.group("v").strip(),
                           "intent": "CURRENT", "form": "CURRENT_INLINE",
                           "line": ln.strip()[:160]})
    # de-dup identical claims inside one entry
    out, seen = [], set()
    for c in claims:
        sig = (c["key"], c["value"], c["intent"])
        if sig in seen:
            continue
        seen.add(sig)
        out.append(c)
    return out


def entry_dates(entry: str) -> list[date]:
    out = []
    for m in DATE_RE.finditer(entry):
        try:
            out.append(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            continue
    return out


def age_days(d: date, today: date) -> int:
    return (today - d).days


def key_matches(verify_key: str, claim: dict) -> bool:
    """Does *claim* talk about the thing *verify_key* names?

    The verify key is written in snake_case ASCII ("hermes_version") while
    the store writes Chinese ("Hermes版本").  Requiring exact equality made
    the ground-truth check silently never fire, which is the worst possible
    failure for a verifier.  Rule: exact match on the normalised forms, else
    fall back to the verify key's FIRST token appearing in the claim key
    ("hermes" -> "hermes版本" matches).
    """
    vk = normalize_key(verify_key)
    ck = normalize_key(claim["raw_key"])
    if not vk or not ck:
        return False
    if vk == ck or vk in ck or ck in vk:
        return True
    first = vk.split("_")[0]
    return len(first) >= 3 and first in ck


def value_is_stale(claim_value: str, needle: str, current: str) -> bool:
    """Is the asserted value the stale one?

    The needle IS the stale value ("v1.0.7").  A claim that mentions the
    needle and does NOT mention the verified current value is asserting the
    stale one.  Comparing whole strings would misfire because a store entry
    carries extra prose ("当前 v1.1.0（2026-12-24 实测）").
    """
    v = normalize_value(claim_value)
    if needle.lower() in v and current.lower() not in v:
        return True
    return False


def primary_part(value: str) -> str:
    """The PRIMARY assertion inside a value, before any secondary assignment.

    "当前 MiniMax-M3.1-Flash（...），备模型=DeepSeek-Flash" -> the part before
    "备模型".  A slot's primary value is what a contradiction is about; the
    fallback model mentioned alongside it is a different slot.
    """
    v = value or ""
    for marker in ("备模型", "备用模型", "次模型", "fallback", "Fallback", "备选"):
        idx = v.find(marker)
        if idx > 0:
            v = v[:idx]
    return v


_IDENT_RE = re.compile(r"[A-Za-z][A-Za-z0-9._+-]{2,}")
_VERSION_RE = re.compile(r"v?\d+\.\d+(?:\.\d+)?")


def identifiers(text: str) -> set[str]:
    """Salient identifier tokens in *text* (model names, versions, paths).

    Compared with EXACT equality, never substring: "minimax-m3" and
    "minimax-m3.1-flash" are different models and must not count as agreeing.
    """
    low = (text or "").lower()
    toks = {t.lower() for t in _IDENT_RE.findall(low)}
    toks |= {v.lower() for v in _VERSION_RE.findall(low)}
    # drop generic noise tokens that would make unrelated values "agree"
    generic = {"the", "and", "for", "with", "from", "true", "false", "none", "null",
               "cfg", "yaml", "com", "http", "https", "www", "config", "model"}
    return {t for t in toks if t not in generic}


def values_conflict(a_value: str, b_value: str) -> bool:
    """Do two asserted values for the same key actually disagree?

    Comparing whole strings flags prose differences as conflicts: two stores
    that both say "MiniMax-M3.1-Flash" but word the surrounding sentence
    differently are NOT in conflict.  Rule:
      1. compare the PRIMARY part of each value;
      2. if both sides carry salient identifiers, they agree iff those
         identifier SETS intersect (exact match, not substring);
      3. if either side has no identifiers, fall back to comparing the
         first clause (up to the first CJK/latin comma).
    """
    pa = primary_part(a_value)
    pb = primary_part(b_value)
    ia = identifiers(pa)
    ib = identifiers(pb)
    if ia and ib:
        return not (ia & ib)
    if ia or ib:
        # one side has no identifier: compare the leading clause only
        ca = re.split(r"[，,、；;]", pa.strip(), 1)[0].strip().lower()
        cb = re.split(r"[，,、；;]", pb.strip(), 1)[0].strip().lower()
        return ca != cb
    ca = re.split(r"[，,、；;]", pa.strip(), 1)[0].strip().lower()
    cb = re.split(r"[，,、；;]", pb.strip(), 1)[0].strip().lower()
    return ca != cb


# --------------------------------------------------------------------------
# checks
# --------------------------------------------------------------------------

def audit_stores(stores: dict[str, list[str]], verify: dict[str, str],
                 today: date, max_age_days: int) -> dict:
    findings: list[dict] = []
    stats: dict = {"stores": {}, "entries_total": 0}

    for name, entries in stores.items():
        stats["entries_total"] += len(entries)
        blob = "\n".join(entries)
        stats["stores"][name] = {
            "entries": len(entries),
            "chars": len(blob),
            "claims": sum(len(extract_claims(e)) for e in entries),
        }

    # ---- C1 validity axis -------------------------------------------------
    for name, entries in stores.items():
        blob = "\n".join(entries)
        markers = has_state_marker(blob)
        if not markers:
            findings.append({
                "check": "C1", "severity": "CONFIRMED", "code": "VALIDITY_AXIS_MISSING",
                "store": name,
                "detail": ("store carries no validity/supersession state marker; "
                           "every entry is implicitly ACTIVE forever, so a stale or "
                           "contradicted entry stays in the system prompt indefinitely"),
                "evidence": "no marker found in: " + ", ".join(
                    ["SUPERSEDED", "superseded_by", "valid_from/valid_to", "已取代", "已失效"]),
            })
        else:
            stats.setdefault("validity_markers", {})[name] = markers

    # ---- C2 / C3 / C4 claim conflicts -------------------------------------
    per_store_claims: dict[str, list[dict]] = {}
    for name, entries in stores.items():
        claims = []
        for i, e in enumerate(entries):
            for c in extract_claims(e):
                c = dict(c, store=name, entry_index=i)
                claims.append(c)
        per_store_claims[name] = claims

    def compatible(a: str, b: str) -> bool:
        if a == "HISTORICAL" and b == "HISTORICAL":
            return True
        if a == "HISTORICAL" or b == "HISTORICAL":
            return False   # handled as SUPERSESSION_CANDIDATE instead
        return True        # CURRENT/UNKNOWN combos are mutually contradictory

    # A key used for MANY different values is a CATEGORY label ("用户偏好"),
    # not a slot ("主模型").  Two different values under a category label are
    # two different facts, NOT a contradiction.  A key used for one or two
    # values is a slot: different values there ARE a conflict.
    def distinct_value_count(store_name: str, key: str) -> int:
        return len({c["value"] for c in per_store_claims[store_name]
                    if c["key"] == key and c["value"]})

    category_keys: set[tuple[str, str]] = set()
    for store_name, claims in per_store_claims.items():
        keys = {c["key"] for c in claims}
        for k in keys:
            if distinct_value_count(store_name, k) >= 3:
                category_keys.add((store_name, k))

    seen_pairs = set()
    for name, claims in per_store_claims.items():
        by_key: dict[str, list[dict]] = {}
        for c in claims:
            by_key.setdefault(c["key"], []).append(c)
        for key, group in by_key.items():
            if len(group) < 2:
                continue
            if (name, key) in category_keys:
                findings.append({
                    "check": "C2", "severity": "CANDIDATE", "code": "CATEGORY_LABEL_REUSED",
                    "store": name, "key": key,
                    "detail": ("key is used for many different values, so it is a category "
                               "label rather than a single slot; pair-level conflict "
                               "detection is not meaningful for it"),
                    "evidence": f'{len({c["value"] for c in group})} distinct values under '
                                f'{group[0]["raw_key"]!r}',
                })
                continue
            for i in range(len(group)):
                for j in range(i + 1, len(group)):
                    a, b = group[i], group[j]
                    if not values_conflict(a["raw_value"], b["raw_value"]):
                        continue
                    if a["intent"] == b["intent"] == "HISTORICAL":
                        continue
                    sig = (name, key, a["value"], b["value"])
                    if sig in seen_pairs:
                        continue
                    seen_pairs.add(sig)
                    volatile = any(h in key for h in VOLATILE_KEY_HINTS)
                    if not compatible(a["intent"], b["intent"]):
                        # already-linked supersession?  then it is NOT a gap.
                        # NOTE: use THIS store's entries, not a loop variable named
                        # "entries" (that name leaked from an outer loop and made
                        # the index go out of range on the second store).
                        cur_entries = stores.get(name, [])
                        linked = any(
                            m in e.lower()
                            for e in (cur_entries[a["entry_index"]] if a["entry_index"] < len(cur_entries) else "",
                                      cur_entries[b["entry_index"]] if b["entry_index"] < len(cur_entries) else "")
                            for m in SUPERSESSION_LINK_MARKERS)
                        if linked:
                            continue
                        findings.append({
                            "check": "C4", "severity": "CANDIDATE",
                            "code": "SUPERSESSION_CANDIDATE", "store": name, "key": key,
                            "detail": ("same key carries a CURRENT and a HISTORICAL value but no "
                                       "supersession marker; the historical value becomes "
                                       "unreachable-by-intent for a current query unless the "
                                       "store records which one supersedes which"),
                            "evidence": f'{a["raw_key"]}={a["raw_value"]!r} ({a["intent"]}) | '
                                        f'{b["raw_key"]}={b["raw_value"]!r} ({b["intent"]})',
                            "volatile_key": volatile,
                        })
                        continue
                    findings.append({
                        "check": "C2", "severity": "CONFIRMED", "code": "CONTRADICTION_SAME_STORE",
                        "store": name, "key": key,
                        "detail": ("two entries assert different values for the same key with "
                                   "compatible intent; both are live in the system prompt"),
                        "evidence": f'{a["raw_key"]}={a["raw_value"]!r} ({a["intent"]}) | '
                                    f'{b["raw_key"]}={b["raw_value"]!r} ({b["intent"]})',
                        "volatile_key": volatile,
                    })

    # ---- C3 cross-store ---------------------------------------------------
    names = list(per_store_claims)
    for x in range(len(names)):
        for y in range(x + 1, len(names)):
            n1, n2 = names[x], names[y]
            g1: dict[str, dict] = {}
            g2: dict[str, dict] = {}
            for c in per_store_claims[n1]:
                g1.setdefault(c["key"], c)
            for c in per_store_claims[n2]:
                g2.setdefault(c["key"], c)
            for key in set(g1) & set(g2):
                a, b = g1[key], g2[key]
                if not values_conflict(a["raw_value"], b["raw_value"]):
                    continue
                if a["intent"] == "HISTORICAL" or b["intent"] == "HISTORICAL":
                    findings.append({
                        "check": "C4", "severity": "CANDIDATE",
                        "code": "SUPERSESSION_CANDIDATE", "store": f"{n1}+{n2}", "key": key,
                        "detail": "cross-store CURRENT/HISTORICAL split without a supersession marker",
                        "evidence": f'{n1}:{a["raw_value"]!r} | {n2}:{b["raw_value"]!r}',
                    })
                    continue
                findings.append({
                    "check": "C3", "severity": "CONFIRMED", "code": "CONTRADICTION_CROSS_STORE",
                    "store": f"{n1}+{n2}", "key": key,
                    "detail": ("the same key has different values in two stores that are both "
                               "injected into the model context"),
                    "evidence": f'{n1}: {a["raw_key"]}={a["raw_value"]!r} | '
                                f'{n2}: {b["raw_key"]}={b["raw_value"]!r}',
                })

    # ---- C5 invalidation orphans ------------------------------------------
    for name, entries in stores.items():
        store_blob = "\n".join(entries)
        # a replacement is recorded only if some entry carries a
        # supersession LINK marker -- not merely the word "改为"/"现为" buried
        # in unrelated prose, which produced a false negative on the real store.
        store_has_link = any(m in store_blob.lower() for m in SUPERSESSION_LINK_MARKERS)
        for i, e in enumerate(entries):
            low = e.lower()
            if not any(c in low for c in INVALIDATION_CUES):
                continue
            if store_has_link:
                continue
            findings.append({
                "check": "C5", "severity": "CANDIDATE", "code": "INVALIDATION_ORPHAN",
                "store": name, "entry_index": i,
                "detail": ("entry declares something dead but no entry in the store records "
                           "the replacement (no supersession link); the old value is "
                           "unrecoverable and the new value may be missing"),
                "evidence": e.replace("\n", " ")[:180],
            })

    # ---- C6 stale-dated ---------------------------------------------------
    for name, entries in stores.items():
        for i, e in enumerate(entries):
            ds = entry_dates(e)
            if not ds:
                continue
            newest = max(ds)
            ad = age_days(newest, today)
            if ad > max_age_days:
                findings.append({
                    "check": "C6", "severity": "CANDIDATE", "code": "STALE_DATED",
                    "store": name, "entry_index": i, "age_days": ad,
                    "detail": (f"entry's newest in-entry date is {newest.isoformat()} "
                               f"({ad} days old, threshold {max_age_days}); if it asserts a "
                               f"current value it needs re-verification"),
                    "evidence": e.replace("\n", " ")[:180],
                })

    # ---- C7 ground-truth verification -------------------------------------
    # Ground truth is the ONLY source allowed to declare a value stale.  The
    # rule: find the entry that mentions the key, then compare its asserted
    # value against the verified current value.  If the store already agrees,
    # nothing is reported.  A bare needle hit without a matching claim must
    # NOT be reported (that was a false positive: the entry may mention the
    # key for a different reason).
    for name, entries in stores.items():
        for key, cur in verify.items():
            needle = cur.get("needle", "")
            current = normalize_value(cur.get("current", ""))
            if not needle or not current:
                continue
            for i, e in enumerate(entries):
                if needle.lower() not in e.lower():
                    continue
                # An entry that DOCUMENTS an absence ("CLI目前断链", "已删除")
                # is correctly reporting the current state -- it is not stale.
                if documents_absence(e):
                    continue
                claims = [c for c in extract_claims(e) if key_matches(key, c)]
                if not claims:
                    continue
                for c in claims:
                    if value_is_stale(c["raw_value"], needle, cur.get("current", "")):
                        findings.append({
                            "check": "C7", "severity": "CONFIRMED",
                            "code": "STALE_CONFIRMED", "store": name, "key": key,
                            "detail": (f"store still asserts {c['raw_value']!r} but the "
                                       f"verified current value is {cur.get('current')!r}"),
                            "evidence": c["line"][:180],
                        })

    confirmed = [f for f in findings if f["severity"] == "CONFIRMED"]
    candidates = [f for f in findings if f["severity"] == "CANDIDATE"]

    # governance verdict
    c1 = any(f["code"] == "VALIDITY_AXIS_MISSING" for f in confirmed)
    contradictions = [f for f in confirmed if f["code"].startswith("CONTRADICTION")]
    stale = [f for f in confirmed if f["code"] == "STALE_CONFIRMED"]

    if not findings:
        status = "ENFORCED"
    elif c1 or contradictions or stale:
        status = "GAP"
    else:
        status = "PARTIAL"

    return {
        "status": status,
        "stats": stats,
        "confirmed_count": len(confirmed),
        "candidate_count": len(candidates),
        "findings": findings,
        "governance": {
            "validity_axis_present": not c1,
            "contradictions": len(contradictions),
            "stale_confirmed": len(stale),
            "supersession_candidates": sum(1 for f in findings if f["code"] == "SUPERSESSION_CANDIDATE"),
            "invalidation_orphans": sum(1 for f in findings if f["code"] == "INVALIDATION_ORPHAN"),
            "stale_dated": sum(1 for f in findings if f["code"] == "STALE_DATED"),
        },
    }


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def load_verify(path: str | None) -> dict:
    if not path:
        return {}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return data if isinstance(data, dict) else {}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stores", nargs="+", help="memory store files (name=path or path)")
    ap.add_argument("--verify", help="JSON file of ground truth: {key: {needle, current}}")
    ap.add_argument("--max-age-days", type=int, default=30)
    ap.add_argument("--today", default="", help="override today's date (YYYY-MM-DD)")
    ap.add_argument("--json", action="store_true", help="emit JSON only")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    if args.today:
        today = datetime.strptime(args.today, "%Y-%m-%d").date()
    else:
        today = date.today()

    stores: dict[str, list[str]] = {}
    for spec in args.stores:
        if "=" in spec and not os.path.exists(spec):
            name, path = spec.split("=", 1)
        else:
            path = spec
            name = os.path.basename(path)
        if not os.path.exists(path):
            print(f"error: store not found: {path}", file=sys.stderr)
            return 2
        with open(path, encoding="utf-8", errors="replace") as fh:
            stores[name] = parse_entries(fh.read())

    if not stores or all(len(v) == 0 for v in stores.values()):
        # fail-open: an empty store proves nothing.  Do NOT report "clean".
        print("NO_DATA: every supplied store is empty. "
              "An empty store cannot demonstrate conflict-freedom; nothing was audited.",
              file=sys.stderr)
        if args.json:
            print(json.dumps({"status": "NO_DATA", "findings": [], "stores": {}}, ensure_ascii=False))
        return 2

    verify = load_verify(args.verify)
    report = audit_stores(stores, verify, today, args.max_age_days)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if report["confirmed_count"] else 0

    if not args.quiet:
        g = report["governance"]
        print(f"status: {report['status']}")
        print(f"entries: {report['stats']['entries_total']}  "
              f"confirmed: {report['confirmed_count']}  candidates: {report['candidate_count']}")
        print(f"validity_axis_present={g['validity_axis_present']} "
              f"contradictions={g['contradictions']} stale_confirmed={g['stale_confirmed']} "
              f"supersession_candidates={g['supersession_candidates']} "
              f"invalidation_orphans={g['invalidation_orphans']} stale_dated={g['stale_dated']}")
        print()
        for f in report["findings"]:
            print(f"[{f['severity']:9s}] {f['check']} {f['code']}"
                  + (f" store={f.get('store')}" if f.get("store") else "")
                  + (f" key={f.get('key')}" if f.get("key") else ""))
            print(f"            {f['detail']}")
            print(f"            evidence: {f.get('evidence','')}")
    return 1 if report["confirmed_count"] else 0


if __name__ == "__main__":
    sys.exit(main())
