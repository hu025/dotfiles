#!/usr/bin/env python3
"""Audit wall-clock (CLOCK_REALTIME) usage in elapsed-time decision sites.

Plane: "clock skew / wall-clock discontinuity as an agent-reliability failure mode".

The rule being audited (from arXiv:2604.21361, microsoft/Agensh#36, and the
monotonic-deadline literature):

    A *duration*, *deadline*, *elapsed age*, *retry eligibility* or *lease age*
    must be measured with a MONOTONIC clock, never with the wall clock.

    Wall clock is only correct for expressing an instant to a human or
    comparing against an external authority's timestamp.

Failure shapes detected (scope-aware, AST-based — never substring matching on
source prose):

  W1_elapsed_two_wall_stamps
      An elapsed duration computed from TWO wall-clock readings:
          t0 = time.time(); ...; time.time() - t0 > budget
      A forward clock step shortens the measured elapsed time (the guard fires
      early); a backward step lengthens it (the guard never fires).

  W2_persisted_stamp_ttl
      A fresh wall clock compared against a stamp that came from OUTSIDE this
      scope (a file mtime, a DB column, a JSON field, a parameter):
          time.time() - float(row["handoff_started_at"]) < GRACE
      The consequence lands in another process: the stamp is meaningless once
      the clock moves.

  W3_absolute_wall_deadline
      A deadline built as `wall_clock + offset`, where the offset is NOT derived
      from a monotonic clock:
          deadline = time.time() + 30
      Forward step expires the deadline early (false timeout); backward step
      postpones it (the timeout silently never fires).

  NOT-A-FINDING: the hybrid pattern
          deadline = datetime.now(UTC) + timedelta(seconds=mono_a - mono_b)
      The *instant* is wall-clock (correct: it crosses a process boundary) and
      the *duration* is monotonic (correct). This is the recommended shape and
      is explicitly recognised and excluded.

Severity comes from the GUARD present in the same scope, not from the site's
name: a site whose verdict decides "this work is eligible / this lease is
free" and has no independent liveness check is SEVERE; one whose consequence is
caught by a pid/file-lock/fingerprint check is MEDIUM.

Usage:
    python3 clock_skew_audit.py --root <source root> [--json] [--limit N]

Exit code 0 always (this is an auditor, not a gate).
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from dataclasses import dataclass, field, asdict
from pathlib import Path

# ── clock vocabulary ────────────────────────────────────────────────────────
WALL_FUNCS = {"time.time", "datetime.now", "datetime.utcnow", "time.time_ns"}
MONO_FUNCS = {
    "time.monotonic",
    "time.monotonic_ns",
    "time.clock_gettime",
    "hermes_time.deadline_clock",
    "deadline_clock",
}

# Cheap source-level pre-filter: a file with no clock call at all cannot be a site.
_CLOCK_HINT_RE = ("time.time", "datetime.now", "utcnow", "monotonic", "clock_gettime", "deadline_clock")

SKIP_MODULES = {
    "hermes_time.py",
    "hermes_cli/timefmt.py",
    "plugins/platforms/matrix/adapter.py",  # ships its own skew detector
}

SKIP_DIR_PARTS = {
    ".venv", "venv", "node_modules", "site-packages", "tests", "test",
    "__pycache__", ".git", "dist", "build", "evals", "vendor", "third_party",
}

GUARD_FUNCS = {
    "_owner_is_live",
    "_pid_exists",
    "pid_exists",
    "start_time_fingerprints_match",
    "_lease_held",
    "lock_fd",
    "flock",
    "_process_start_time",
    "process_exists",
}

DEADLINE_NAMES = {
    "deadline", "next_due", "next_retry_at", "retry_at", "expires_at",
    "expire_at", "expiry_at", "timeout_at", "budget_deadline",
    "lease_expires", "lease_until", "retry_deadline", "not_after",
}

STAMP_NAMES = {
    "stamp", "stamped", "claimed_at", "progress_at", "handoff_started_at",
    "written_at", "fetched_at", "last_activity", "startup_ts", "granted_at",
    "cached_at", "t0", "t_start", "started_at", "created_at", "updated_at",
}

# A name that denotes a DURATION, not a timestamp. Subtracting a duration from
# a wall-clock reading yields another wall-clock INSTANT (a cutoff), which is
# correct usage when compared against other wall-clock stamps — so these
# operands must NOT be reported as "persisted stamp" findings.
DURATION_OPERAND_RE = re.compile(
    r"(_seconds|_secs|_ms|_dur|_duration|_age|_timeout|_interval|_ttl|"
    r"_grace|_delay|_wait|_budget|_limit|_max_age|_window|_period)$"
)


def _dotted(node: ast.AST) -> str:
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    return ".".join(reversed(parts))


# A stamp-like name: it ends in a timestamp-ish suffix. This is the signal that
# the operand is a *moment in time* rather than a duration or an opaque value.
STAMP_SUFFIX_RE = re.compile(
    r"(_at|_ts|_time|_stamp|_mtime|_stamp|_utc|_epoch|_since)$"
)
# Explicit stamp words anywhere in the name.
STAMP_WORDS = ("claimed", "progress", "handoff", "written", "fetched", "granted",
               "started", "created", "updated", "acquired", "expires", "expiry",
               "last_activity", "activity", "timestamp", "mtime", "ctime")


def _is_stamp_name(name: str) -> bool:
    """True when *name* reads like a timestamp (a moment in time)."""
    if name in STAMP_NAMES:
        return True
    low = name.lower()
    if STAMP_SUFFIX_RE.search(low):
        # `_at` / `_ts` / `_time` suffixes are the strong signal
        return True
    return any(w in low for w in STAMP_WORDS)


def _src(node: ast.AST) -> str:
    try:
        return ast.unparse(node)
    except Exception:  # pragma: no cover
        return "<unparseable>"


@dataclass
class Site:
    kind: str
    name: str
    expr: str
    lineno: int
    note: str


class ScopeVisitor(ast.NodeVisitor):
    """Collect origins / guards / sites for ONE scope in a single traversal.

    Nested functions are NOT descended into: they are visited as their own
    scope by the module-level driver.
    """

    def __init__(self) -> None:
        self.origin: dict[str, str] = {}   # name -> 'wall' | 'mono' | 'foreign'
        self.guards: set[str] = set()
        self.sites: list[Site] = []
        self._params: set[str] = set()

    # -- helpers ---------------------------------------------------------
    def _clock_kind(self, node: ast.AST | None) -> str | None:
        if node is None:
            return None
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call):
                d = _dotted(sub.func)
                if d in WALL_FUNCS:
                    return "wall"
                if d in MONO_FUNCS:
                    return "mono"
        return None

    def _has_mono(self, node: ast.AST) -> bool:
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call) and _dotted(sub.func) in MONO_FUNCS:
                return True
        return False

    def _record_origin(self, name: str, node: ast.AST | None) -> None:
        kind = self._clock_kind(node)
        if kind:
            self.origin[name] = kind

    # -- traversal -------------------------------------------------------
    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        # Record the function's own parameters as foreign stamps, but do not
        # descend into its body (the driver analyses it as its own scope).
        args = node.args
        for a in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
            self.origin.setdefault(a.arg, "foreign")
        if args.vararg:
            self.origin.setdefault(args.vararg.arg, "foreign")
        if args.kwarg:
            self.origin.setdefault(args.kwarg.arg, "foreign")

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

    def visit_Assign(self, node: ast.Assign) -> None:
        for tgt in node.targets:
            if isinstance(tgt, ast.Name):
                self._record_origin(tgt.id, node.value)
                self._check_deadline_assign(tgt.id, node.value, node.lineno)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if isinstance(node.target, ast.Name):
            self._record_origin(node.target.id, node.value)
            self._check_deadline_assign(node.target.id, node.value, node.lineno)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if isinstance(node.target, ast.Name):
            self._record_origin(node.target.id, node.value)
        self.generic_visit(node)

    def _check_deadline_assign(self, name: str, value: ast.AST | None, lineno: int) -> None:
        """W3: `deadline = wall + offset` with a non-monotonic offset."""
        if name.lower() not in DEADLINE_NAMES or value is None:
            return
        if not isinstance(value, ast.BinOp) or not isinstance(value.op, ast.Add):
            return
        if self._clock_kind(value) != "wall":
            return
        if self._has_mono(value):
            return  # hybrid pattern: instant is wall, duration is monotonic -> correct
        self.sites.append(Site(
            kind="W3_absolute_wall_deadline",
            name=name,
            expr=_src(value),
            lineno=lineno,
            note="absolute deadline built from the wall clock with a non-monotonic offset; "
                 "forward step expires it early, backward step postpones it indefinitely",
        ))

    def visit_Call(self, node: ast.Call) -> None:
        d = _dotted(node.func)
        if d in GUARD_FUNCS:
            self.guards.add(d)
        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        if isinstance(node.op, ast.Sub):
            self._check_elapsed(node)
        self.generic_visit(node)

    def _check_elapsed(self, node: ast.BinOp) -> None:
        """`A - B` where A is a fresh clock reading and B is a stamp.

        B may be a plain name, an attribute (`row.expires_at`) or a subscript
        (`row["expires_at"]`). All three carry a stamp from outside the scope.
        """
        left_kind = self._clock_kind(node.left)
        if left_kind == "mono":
            return
        if left_kind != "wall":
            return
        right = node.right
        operand_name, origin = self._operand(right)
        if operand_name is None:
            return
        if origin == "mono":
            return
        # A DURATION operand yields a wall-clock instant (a cutoff), not an
        # elapsed age: `time.time() - max_age_seconds` is correct usage.
        if origin != "wall" and DURATION_OPERAND_RE.search(operand_name):
            return
        if origin == "wall":
            self.sites.append(Site(
                kind="W1_elapsed_two_wall_stamps",
                name=operand_name,
                expr=_src(node),
                lineno=node.lineno,
                note="elapsed duration computed from two wall-clock readings; "
                     "a forward clock step shrinks it, a backward step grows it",
            ))
        elif _is_stamp_name(operand_name):
            # Only report when the operand actually READS like a timestamp.
            # A generic foreign name (`row`, `value`, `x`) carries no signal:
            # `time.time() - value` is far more often "now minus a duration
            # in a variable of unknown provenance" than "now minus a stamp".
            self.sites.append(Site(
                kind="W2_persisted_stamp_ttl",
                name=operand_name,
                expr=_src(node),
                lineno=node.lineno,
                note="fresh wall clock compared against a stamp from outside this scope "
                     "(file/DB/JSON/parameter); the stamp loses meaning once the clock moves",
            ))

    def _operand(self, node: ast.AST) -> tuple[str | None, str | None]:
        """Return (name, origin) for the right-hand operand of a subtraction.

        Handles `x`, `obj.attr`, `row["key"]`, and any of those wrapped in a
        numeric coercion (`float(row["expires_at"])`).
        """
        # unwrap numeric coercions: float(x) / int(x)
        if isinstance(node, ast.Call):
            d = _dotted(node.func)
            if d in ("float", "int") and node.args:
                return self._operand(node.args[0])
            return None, None
        if isinstance(node, ast.Name):
            return node.id, self.origin.get(node.id, "foreign")
        if isinstance(node, ast.Attribute):
            # `self._last` may have been assigned from the wall clock in this
            # scope; that makes it an in-process elapsed measurement (W1).
            if node.attr in self.origin:
                return node.attr, self.origin[node.attr]
            return node.attr, "foreign"
        if isinstance(node, ast.Subscript):
            # `row["expires_at"]` -> the key names the stamp
            key = node.slice
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                return key.value, "foreign"
            return None, None
        return None, None


class ModuleAnalyzer:
    """Drives per-scope analysis over one module."""

    def __init__(self, tree: ast.AST):
        self.tree = tree
        self.results: list[tuple[ScopeVisitor, list[Site]]] = []

    def run(self) -> list[tuple[ScopeVisitor, list[Site]]]:
        # module-level scope
        mv = ScopeVisitor()
        mv.visit(self.tree)
        if mv.sites:
            self.results.append((mv, mv.sites))
        # each function is its own scope
        for node in ast.walk(self.tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                sv = ScopeVisitor()
                # seed with the function's own parameters as foreign
                args = node.args
                for a in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
                    sv.origin.setdefault(a.arg, "foreign")
                if args.vararg:
                    sv.origin.setdefault(args.vararg.arg, "foreign")
                if args.kwarg:
                    sv.origin.setdefault(args.kwarg.arg, "foreign")
                for stmt in node.body:
                    sv.visit(stmt)
                if sv.sites:
                    self.results.append((sv, sv.sites))
        return self.results


def _severity(kind: str, has_guard: bool) -> str:
    return "MEDIUM" if has_guard else "SEVERE"


@dataclass
class Finding:
    path: str
    lineno: int
    kind: str
    name: str
    expr: str
    severity: str
    guard: str
    note: str


@dataclass
class Report:
    root: str
    files_scanned: int = 0
    files_with_clock_calls: int = 0
    scopes_with_findings: int = 0
    findings: list[Finding] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for f in self.findings:
            out[f.severity] = out.get(f.severity, 0) + 1
        return out


def audit(root: Path, limit: int | None = None) -> Report:
    rep = Report(root=str(root))
    if not root.is_dir():
        rep.skipped.append(f"root not a dir: {root}")
        return rep

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIR_PARTS]
        for fn in sorted(filenames):
            if not fn.endswith(".py"):
                continue
            if fn in SKIP_MODULES:
                continue
            p = Path(dirpath) / fn
            try:
                src = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                rep.skipped.append(str(p))
                continue
            rep.files_scanned += 1
            if not any(h in src for h in _CLOCK_HINT_RE):
                continue
            rep.files_with_clock_calls += 1
            try:
                tree = ast.parse(src, filename=str(p))
            except SyntaxError:
                rep.skipped.append(str(p))
                continue
            for visitor, sites in ModuleAnalyzer(tree).run():
                rep.scopes_with_findings += 1
                has_guard = bool(visitor.guards)
                for s in sites:
                    rep.findings.append(Finding(
                        path=str(p),
                        lineno=s.lineno,
                        kind=s.kind,
                        name=s.name,
                        expr=s.expr[:170],
                        severity=_severity(s.kind, has_guard),
                        guard=",".join(sorted(visitor.guards)) if has_guard else "none",
                        note=s.note,
                    ))
            if limit and len(rep.findings) >= limit:
                return rep
    return rep


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="audit wall-clock elapsed-time decision sites")
    ap.add_argument("--root", required=True)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args(argv)

    rep = audit(Path(args.root), args.limit)

    if args.json:
        print(json.dumps({
            "root": rep.root,
            "files_scanned": rep.files_scanned,
            "files_with_clock_calls": rep.files_with_clock_calls,
            "scopes_with_findings": rep.scopes_with_findings,
            "counts": rep.counts(),
            "findings": [asdict(f) for f in rep.findings],
            "skipped": rep.skipped,
        }, ensure_ascii=False, indent=2))
        return 0

    print(f"clock-skew audit — root={rep.root} files={rep.files_scanned} "
          f"with_clock={rep.files_with_clock_calls} scopes_hit={rep.scopes_with_findings}")
    c = rep.counts()
    print("counts: " + (", ".join(f"{k}={v}" for k, v in sorted(c.items())) or "none"))
    order = {"SEVERE": 0, "MEDIUM": 1}
    for f in sorted(rep.findings, key=lambda x: (order.get(x.severity, 9), x.path, x.lineno)):
        rel = os.path.relpath(f.path, rep.root)
        print(f"\n[{f.severity}] {rel}:{f.lineno}  {f.kind}  ({f.name})  guard={f.guard}")
        print(f"    {f.expr}")
        if f.note:
            print(f"    -> {f.note}")
    if rep.skipped:
        print(f"\nskipped (unreadable/parse error): {len(rep.skipped)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
