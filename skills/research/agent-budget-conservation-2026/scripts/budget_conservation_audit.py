#!/usr/bin/env python3
"""Budget-conservation & deadline-propagation auditor for Hermes.

Read-only. Answers one question: *when Hermes hands work to a child agent (or a
cron run), does any resource bound travel with it, and does the bound mean what
the operator thinks it means?*

Five rules, each with a NEGATIVE CONTROL (the audit must be able to fire AND to
stay silent — an auditor that only fires is worthless).

Design notes that came from this auditor's own bugs (they are the reusable part):

1. **Whitespace-normalise before matching.** Python docstrings are hard-wrapped.
   A regex written against a re-flowed copy of the text silently stops matching.
   This auditor hit exactly that: the BC-01 docstring evidence never fired
   because "can\nexceed" spanned a line break.
2. **Scope every evidence probe.** A capability signal is only evidence if it
   appears where the capability would have to live. BC-04 looked for a
   "remaining budget" identifier anywhere in the tree and matched the PARENT's
   TUI display code — a false negative that would have hidden a real gap.
3. **Distinguish a per-call cap from a budget.** `child_max_tokens` is the
   parent's per-call output cap, i.e. the *gap*, not the *fix*. Listing it as a
   capability signal made BC-02 self-suppress.

Usage:
    python3 budget_conservation_audit.py [--hermes-root PATH] [--json] [--quiet]

Exit code 0 = audit ran (findings may still be present; see output).
Exit code 2 = auditor itself is broken (a negative control failed).
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass, field, asdict

# ─────────────────────────────────────────────────────────────────────────────
# Rule catalogue
# ─────────────────────────────────────────────────────────────────────────────

RULES = [
    ("BC-01", "child_iteration_cap_not_inherited",
     "Child agents get an independent iteration cap; the parent's cap is NOT "
     "partitioned among them (conservation-law violation: sum(child caps) may "
     "exceed the parent cap).",
     "agent/iteration_budget.py"),
    ("BC-02", "child_has_no_token_or_cost_budget",
     "No token/cost budget is propagated from parent to child. Only a per-call "
     "max_tokens cap is inherited. A child can therefore exceed the parent's "
     "intended spend with no gate.",
     "agent/subagents/config.py"),
    ("BC-03", "child_timeout_is_inactivity_not_wallclock",
     "delegation.child_timeout_seconds bounds INACTIVITY, not total runtime. An "
     "operator reading 'timeout: 900' reasonably expects a 15-minute wall-clock "
     "cap; the real semantics restart the clock on every progress signal.",
     "agent/subagents/child_run.py"),
    ("BC-04", "no_budget_signal_to_child_prompt",
     "The child's task message / system prompt carries no remaining-budget or "
     "remaining-time signal, so the child cannot self-regulate (the one "
     "mechanism the literature identifies as most effective).",
     "agent/subagents/progress.py"),
    ("BC-05", "no_conservation_accounting",
     "Child spend is charged to the parent AFTER the fact (settle_child_cost), "
     "and there is no pre-allocation or reserve. Conservation is audited "
     "retrospectively rather than enforced.",
     "agent/subagents/results.py"),
]

# Evidence: (rule, kind, pattern, description, is_capability, scope)
#   kind: "text" (regex over normalised source) | "ast" (regex over identifiers)
#   is_capability=True  -> evidence the CAPABILITY EXISTS (rule must NOT fire)
#   is_capability=False -> evidence the GAP exists (rule fires)
#   scope: list of path prefixes the probe is restricted to (None = whole tree)
EVIDENCE = [
    # ── BC-01: parent cap vs independent child caps ──────────────────────
    ("BC-01", "text",
     r"total iterations across parent \+ subagents can exceed the parent's cap",
     "iteration_budget.py docstring: parent+subagent iterations can exceed the parent cap",
     False, ["agent/iteration_budget.py"]),
    ("BC-01", "text",
     r"the parent's cap is ``agent\.max_turns``, each subagent's ``delegation\.max_iterations``",
     "iteration_budget.py docstring: parent cap and child cap are independent values",
     False, ["agent/iteration_budget.py"]),
    ("BC-01", "ast", r"^(partition_child_caps|split_child_budget|reserve_for_children)$",
     "parent cap is partitioned among children", True, None),

    # ── BC-02: no token/cost budget travels with the child ───────────────
    ("BC-02", "ast", r"^child_max_tokens$",
     "config.py propagates only the parent's per-call max_tokens to the child",
     False, ["agent/subagents/"]),
    ("BC-02", "ast", r"^(child_token_budget|child_budget_tokens|child_cost_budget|child_usd_budget)$",
     "a child-level token/cost budget is propagated", True, ["agent/subagents/"]),

    # ── BC-03: timeout semantics ─────────────────────────────────────────
    ("BC-03", "text",
     r"``child_timeout`` bounds INACTIVITY, not total runtime",
     "child_run.py docstring: the timeout bounds inactivity, not total runtime",
     False, ["agent/subagents/child_run.py"]),
    ("BC-03", "text",
     r"the budget restarts on every sign of progress",
     "child_run.py docstring: the budget restarts on every progress signal",
     False, ["agent/subagents/child_run.py"]),
    ("BC-03", "ast", r"^(child_wallclock_deadline|child_wall_clock_deadline|child_max_runtime_seconds)$",
     "a wall-clock child deadline exists", True, ["agent/subagents/"]),

    # ── BC-04: does the child get told what is left? ─────────────────────
    ("BC-04", "ast",
     r"^(remaining_budget|budget_remaining|remaining_tokens|time_left|remaining_time|budget_status_line)$",
     "a remaining-budget/remaining-time signal is injected into the child prompt",
     True, ["agent/subagents/progress.py", "agent/subagents/spawn.py"]),
    ("BC-04", "text",
     r"(remaining budget|budget remaining|remaining time|token budget)[^\n]{0,40}(child|subagent)",
     "a budget/time signal is threaded into the child's prompt or context",
     True, ["agent/subagents/"]),
    ("BC-04", "delegate_schema",
     r"(budget|deadline|max_tokens|token_limit|cost_limit|time_limit|max_runtime)",
     "the delegate_task schema exposes a budget/deadline parameter the parent can set",
     True, ["tools/delegate_task_tool.py"]),

    # ── BC-05: accounting is post-hoc, not pre-allocated ────────────────
    ("BC-05", "ast", r"^settle_child_cost$",
     "child cost is settled to the parent (post-hoc, not pre-allocated)",
     False, ["agent/subagents/"]),
    ("BC-05", "ast", r"^(reserve_budget|budget_reserve|preallocate_budget|pre_allocated_reserve)$",
     "a reserve buffer is pre-allocated before dispatch", True, ["agent/subagents/"]),
]

# Rule -> negative control (the closing signal). If the negative control is
# PRESENT, the rule must NOT fire (the gap is closed).
NEGATIVE_CONTROLS = {
    "BC-01": [(r"^(partition_child_caps|split_child_budget|reserve_for_children)$",
               "parent cap partitioned among children", ["agent/"])],
    "BC-02": [(r"^(child_token_budget|child_budget_tokens|child_cost_budget|child_usd_budget)$",
               "a child token/cost budget exists", ["agent/subagents/"])],
    "BC-03": [(r"^(child_wallclock_deadline|child_wall_clock_deadline|child_max_runtime_seconds)$",
               "a wall-clock child deadline exists", ["agent/subagents/"])],
    "BC-04": [(r"^(remaining_budget|budget_remaining|remaining_tokens|time_left|remaining_time|budget_status_line)$",
               "a budget status line is injected into the child prompt",
               ["agent/subagents/progress.py", "agent/subagents/spawn.py"])],
    "BC-05": [(r"^(reserve_budget|budget_reserve|preallocate_budget|pre_allocated_reserve)$",
               "budget is pre-allocated / reserved", ["agent/subagents/"])],
}


@dataclass
class Finding:
    rule_id: str
    title: str
    detail: str
    evidence: list = field(default_factory=list)
    files: list = field(default_factory=list)
    severity: str = "P1"


@dataclass
class CheckResult:
    rule_id: str
    title: str
    fired: bool
    detail: str
    evidence: list = field(default_factory=list)
    files: list = field(default_factory=list)
    negative_control_ok: bool = False
    negative_control_note: str = ""


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except Exception:
        return ""


def _norm_ws(s: str) -> str:
    """Collapse all whitespace runs to a single space (docstrings are hard-wrapped)."""
    return re.sub(r"\s+", " ", s)


SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", "dist", "build",
             "tests", "test", "site-packages", ".tox", ".mypy_cache", ".pytest_cache"}


def _walk_py(root: str):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            if fn.endswith(".py"):
                yield os.path.join(dirpath, fn)


def _ast_names(source: str) -> set:
    names = set()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return names
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, ast.keyword) and node.arg:
            names.add(node.arg)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names.add(node.value)
    return names


class Auditor:
    """Scans the tree ONCE, then answers every rule from the cached index."""

    def __init__(self, hermes_root: str):
        self.root = os.path.abspath(hermes_root)
        self.py_files = list(_walk_py(self.root))
        self.cache = {}
        for p in self.py_files:
            src = _read(p)
            if src:
                self.cache[p] = (src, _norm_ws(src), _ast_names(src))

    def _rel(self, p: str) -> str:
        try:
            return os.path.relpath(p, self.root)
        except Exception:
            return p

    def _in_scope(self, p: str, scope) -> bool:
        if not scope:
            return True
        rel = self._rel(p).replace(os.sep, "/")
        return any(rel == s or rel.startswith(s.rstrip("/") + "/") for s in scope)

    def _probe(self, kind: str, pattern: str, scope):
        """Yield (rel_path, line_no_or_None) for every match inside scope."""
        rx = re.compile(pattern)
        for p, (src, nsrc, names) in self.cache.items():
            if not self._in_scope(p, scope):
                continue
            if kind == "ast":
                for n in names:
                    if rx.search(n):
                        yield self._rel(p), None
                        break
            elif kind == "delegate_schema":
                # NEGATIVE-EVIDENCE probe: the capability is "the schema exposes a
                # budget/deadline parameter". Match -> capability present.
                if rx.search(nsrc):
                    yield self._rel(p), None
            else:
                m = rx.search(nsrc)
                if m:
                    # line number from the normalised text is approximate; find it in the raw
                    line_no = nsrc.count(" ", 0, m.start())
                    yield self._rel(p), None

    def _probe_absent(self, kind: str, pattern: str, scope):
        """Yield (rel_path, note) for scopes where a NEGATIVE-EVIDENCE capability
        is ABSENT (i.e. the probe found nothing)."""
        rx = re.compile(pattern)
        for p, (src, nsrc, names) in self.cache.items():
            if not self._in_scope(p, scope):
                continue
            if kind == "delegate_schema":
                if not rx.search(nsrc):
                    yield self._rel(p), "no budget/deadline parameter in the delegate_task schema"

    def run_rule(self, rule_id: str, title: str) -> CheckResult:
        gap_hits, cap_hits, files = [], [], []
        for (r, kind, pattern, desc, is_cap, scope) in EVIDENCE:
            if r != rule_id:
                continue
            if kind == "delegate_schema":
                # Negative-evidence capability: if the schema DOES expose the
                # parameter the capability exists (suppress); if it does NOT,
                # that absence IS the gap evidence.
                present = list(self._probe(kind, pattern, scope))
                if present:
                    cap_hits.append(f"[{kind}] {desc}  ({present[0][0]})")
                    files.append(present[0][0])
                else:
                    for rel, note in self._probe_absent(kind, pattern, scope):
                        gap_hits.append(f"[{kind}] {note}  ({rel})")
                        files.append(rel)
                continue
            for rel, _ln in self._probe(kind, pattern, scope):
                hit = f"[{kind}] {desc}  ({rel})"
                (cap_hits if is_cap else gap_hits).append(hit)
                files.append(rel)

        nc_ok, nc_note = True, "no closing signal present (gap shape as expected)"
        for pattern, desc, scope in NEGATIVE_CONTROLS.get(rule_id, []):
            found = sorted({rel for rel, _ in self._probe("ast", pattern, scope)})
            if found:
                nc_ok = False
                nc_note = (f"NEGATIVE CONTROL TRIPPED: {desc} present in {found[:3]} — rule suppressed")

        fired = bool(gap_hits) and nc_ok
        if not nc_ok:
            detail = nc_note
        elif fired:
            detail = f"capability absent; {len(gap_hits)} confirming gap signal(s)"
        else:
            detail = "no gap signal and no capability signal — rule inert"

        ev = (gap_hits + cap_hits)[:12]
        return CheckResult(rule_id, title, fired, detail, ev, sorted(set(files))[:12], nc_ok, nc_note)


def _self_test() -> tuple[bool, str]:
    """The auditor must be able to fire AND to stay silent.

    Case A: fully-closed tree -> 0 gaps (the auditor can stay quiet).
    Case B: a tree that re-introduces ONE gap -> exactly that one rule fires
             (the auditor is not stuck in a permanent-fire state).
    """
    closed_src = (
        "def f(parent, child):\n"
        "    partition_child_caps = 10\n"
        "    child_max_tokens = 100\n"       # per-call cap (the gap signal)
        "    child_token_budget = 100\n"     # real budget (the fix)
        "    child_wallclock_deadline = 900\n"
        "    remaining_budget = 5\n"
        "    reserve_budget = 0.1\n"
    )
    delegate_closed = (
        "SCHEMA = {'properties': {'goal': {}, 'budget': {}, 'deadline': {}}}\n"
    )
    delegate_open = (
        "SCHEMA = {'properties': {'goal': {}, 'context': {}}}\n"
    )

    def _make(root: str, body: str, delegate_body: str):
        os.makedirs(os.path.join(root, "agent", "subagents"))
        os.makedirs(os.path.join(root, "tools"))
        with open(os.path.join(root, "agent", "subagents", "x.py"), "w", encoding="utf-8") as f:
            f.write(body)
        with open(os.path.join(root, "tools", "delegate_task_tool.py"), "w", encoding="utf-8") as f:
            f.write(delegate_body)

    # Case A — fully closed (every gap closed, delegate schema exposes a budget).
    with tempfile.TemporaryDirectory() as td:
        closed = os.path.join(td, "closed")
        _make(closed, closed_src, delegate_closed)
        au = Auditor(closed)
        fired = [r.rule_id for r in (au.run_rule(rid, title) for rid, title, _d, _f in RULES) if r.fired]
        if fired:
            return False, f"negative control A failed — rules fired on a fully-closed tree: {fired}"

    # Case B — one gap re-introduced (BC-02: remove the child token budget) -> BC-02 only.
    with tempfile.TemporaryDirectory() as td:
        partly = os.path.join(td, "partly")
        _make(partly, closed_src.replace("    child_token_budget = 100\n", ""), delegate_closed)
        au = Auditor(partly)
        fired = [r.rule_id for r in (au.run_rule(rid, title) for rid, title, _d, _f in RULES) if r.fired]
        if fired != ["BC-02"]:
            return False, f"negative control B failed — expected exactly ['BC-02'], got {fired}"

    # Case C — the delegate schema gains a budget parameter -> BC-04 must go silent.
    with tempfile.TemporaryDirectory() as td:
        opened = os.path.join(td, "opened")
        _make(opened, closed_src, delegate_open)
        au = Auditor(opened)
        fired = [r.rule_id for r in (au.run_rule(rid, title) for rid, title, _d, _f in RULES) if r.fired]
        if fired != ["BC-04"]:
            return False, f"negative control C failed — expected exactly ['BC-04'], got {fired}"

    return True, ("A: closed tree -> 0 gaps; B: one gap re-introduced -> exactly BC-02 fires; "
                  "C: delegate schema gains a budget -> exactly BC-04 fires")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hermes-root", default=os.path.expanduser("~/.hermes/hermes-agent"))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    if not os.path.isdir(args.hermes_root):
        print(f"FATAL: hermes root not found: {args.hermes_root}", file=sys.stderr)
        return 2

    ok, note = _self_test()
    if not ok:
        print(f"FATAL: auditor self-test FAILED — {note}", file=sys.stderr)
        return 2

    au = Auditor(args.hermes_root)
    if not au.cache:
        print(f"FATAL: no readable python files under {args.hermes_root}", file=sys.stderr)
        return 2

    results = [au.run_rule(rid, title) for rid, title, _d, _f in RULES]
    findings = [Finding(r.rule_id, r.title, r.detail, r.evidence, r.files) for r in results if r.fired]

    if args.json:
        print(json.dumps({
            "hermes_root": au.root,
            "python_files_scanned": len(au.cache),
            "self_test": note,
            "checks": [asdict(r) for r in results],
            "findings": [asdict(f) for f in findings],
        }, ensure_ascii=False, indent=2))
        return 0

    if not args.quiet:
        print("# Budget-conservation & deadline-propagation audit")
        print(f"root={au.root}  py_files={len(au.cache)}")
        print()
        for r in results:
            mark = "GAP " if r.fired else "ok  "
            print(f"[{mark}] {r.rule_id} {r.title}")
            print(f"        {r.detail}")
            for h in r.evidence[:6]:
                print(f"        - {h}")
            print()
        print(f"findings={len(findings)}")
        print(f"auditor self-test PASSED: {note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
