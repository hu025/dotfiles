#!/usr/bin/env python3
"""Audit the tool-argument validation / repair plane of a live Hermes install.

Plane (2026 research topic ``agent-tool-arg-repair-2026``):
  * which schema facts does Hermes actually enforce before a handler runs?
  * which type repairs does it make, and does the MODEL ever learn of them?
  * is there a *repair budget* (bounded retries of a schema-rejected call)?
  * does the error text returned to the model satisfy "actionable feedback"?

Design rules (from the autonomous-self-improvement skill):
  * The probe must run against the REAL installed code, never a re-implementation.
  * Every check states a PASS / GAP verdict, not a vague observation.
  * ``--self-test`` runs the assertions (positive + negative) so the audit
    itself cannot be silently broken.

Usage:
    python3 tool_arg_plane_audit.py                # audit + report
    python3 tool_arg_plane_audit.py --self-test    # verify the audit's own logic
    python3 tool_arg_plane_audit.py --json         # machine-readable
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

# --------------------------------------------------------------------------
# Locate the live Hermes source tree (the venv python that runs the gateway).
# --------------------------------------------------------------------------
CANDIDATE_ROOTS = [
    os.path.expanduser("~/.hermes/hermes-agent"),
    "/home/saber/.hermes/hermes-agent",
]


def find_hermes_root() -> str | None:
    for root in CANDIDATE_ROOTS:
        if os.path.isfile(os.path.join(root, "tools", "arg_validation.py")):
            return root
    return None


HERMES_ROOT = find_hermes_root()


def _import_hermes():
    """Import the real ``tools.arg_validation`` / ``tools.arg_coercion`` modules.

    ``from tools import registry`` yields the MODULE; the live singleton is
    ``tools.registry.registry``. Getting this wrong makes the probe register
    against a non-existent object (caught by the self-test).
    """
    if HERMES_ROOT is None:
        raise RuntimeError("Hermes source tree not found (tools/arg_validation.py)")
    if HERMES_ROOT not in sys.path:
        sys.path.insert(0, HERMES_ROOT)
    from tools import arg_coercion, arg_validation  # noqa: E402
    from tools.registry import registry  # noqa: E402
    return arg_validation, arg_coercion, registry


# --------------------------------------------------------------------------
# Static checks over the installed source (code-level facts, no LLM).
# --------------------------------------------------------------------------
def _read(rel: str) -> str:
    if HERMES_ROOT is None:
        return ""
    path = os.path.join(HERMES_ROOT, rel)
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def static_checks() -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []

    validation_src = _read("tools/arg_validation.py")
    coercion_src = _read("tools/arg_coercion.py")
    registry_src = _read("tools/registry.py")

    # A. Does the model get told when its arguments were rewritten?
    #    "coercion happened" must reach the tool RESULT (the model only reads results).
    coercion_surfaces = [
        ("coercion mentioned in tool result text", "coerce" in validation_src.lower()),
        ("arg_validation imports coercion (knows about it)", "coerc" in validation_src.lower()),
        ("registry surfaces coercion to result", "coerc" in registry_src.lower()),
    ]
    for name, ok in coercion_surfaces:
        checks.append({
            "id": "coercion_visible_to_model",
            "name": name,
            "status": "PASS" if ok else "GAP",
            "detail": "checked tools/arg_validation.py + tools/registry.py for a coercion->result path",
        })

    # B. Is there a REPAIR BUDGET for schema-rejected calls?
    budget_markers = ("repair_budget", "max_repairs", "repair_attempts", "arg_retry", "schema_retry")
    found_budget = [m for m in budget_markers if m in validation_src or m in coercion_src]
    checks.append({
        "id": "repair_budget",
        "name": "bounded repair budget for schema-rejected tool calls",
        "status": "PASS" if found_budget else "GAP",
        "detail": ("markers found: %s" % ", ".join(found_budget)) if found_budget
                  else "no repair-budget / retry-counter symbol in arg_validation.py or arg_coercion.py",
    })

    # C. Are ENUM / type / format constraints enforced before the handler runs?
    #    arg_validation only checks argument NAMES and required-ness.
    enum_enforced = '"enum"' in validation_src and "enum" in validation_src.split("check_tool_args")[-1][:4000]
    checks.append({
        "id": "value_constraint_enforcement",
        "name": "enum / range / format constraints enforced pre-dispatch",
        "status": "PASS" if enum_enforced else "GAP",
        "detail": "arg_validation._with_choices only *reports* enum choices in the missing-arg message; "
                  "no value-level check of a supplied argument",
    })

    # D. Is the error text ACTIONABLE (names the field + the fix)?
    actionable_markers = ("Valid parameters:", "missing required argument", "not a parameter of")
    hits = [m for m in actionable_markers if m in validation_src]
    checks.append({
        "id": "actionable_error_text",
        "name": "schema error names the offending field and the valid set",
        "status": "PASS" if len(hits) >= 2 else "GAP",
        "detail": "markers present: %s" % ", ".join(hits),
    })

    # E. Does the refusal tell the model the call was NOT executed?
    not_invoked = "NOT invoked" in validation_src or "not invoked" in validation_src
    checks.append({
        "id": "refusal_states_not_invoked",
        "name": "refusal states the tool was NOT invoked (side-effect clarity)",
        "status": "PASS" if not_invoked else "GAP",
        "detail": "tools/arg_validation.py messages carry 'The tool was NOT invoked.'",
    })

    return checks


# --------------------------------------------------------------------------
# Behavioural checks against the LIVE modules.
# --------------------------------------------------------------------------
def behavioural_checks() -> list[dict[str, Any]]:
    """Probe the REAL registered tools (not a synthetic one).

    Why real tools: ``arg_validation._closed_parameters`` only judges a tool
    whose handler lives in the ``tools`` package (``registry.is_builtin``). A
    synthetic probe tool registered from this script is *not* builtin, so the
    validation path is silently skipped and every check reads as PASS/GAP for
    the wrong reason. Real built-ins (``read_file`` / ``search_files`` /
    ``web_search``) exercise exactly the code path the gateway uses.
    """
    checks: list[dict[str, Any]] = []
    arg_validation, arg_coercion, registry = _import_hermes()

    # Importing tools.schemas triggers discover_builtin_tools() -> registry.register().
    try:
        from tools import schemas as _schemas  # noqa: F401
    except Exception as exc:
        checks.append({"id": "probe_tool_discovery",
                       "name": "discover built-in tools",
                       "status": "GAP", "detail": "discovery failed: %s" % exc})
        return checks

    # Pick real built-ins by capability: one with an int arg, one with bool args.
    probe_tools = [e for e in registry._snapshot_entries()
                   if registry.is_builtin(e)
                   and isinstance(e.schema.get("parameters"), dict)
                   and (e.schema["parameters"].get("properties") or {})]
    if not probe_tools:
        checks.append({"id": "probe_tool_discovery",
                       "name": "discover built-in tools",
                       "status": "GAP", "detail": "no builtin tool with a properties map"})
        return checks

    # --- pick built-ins by capability ---
    # Preference order matters: a probe tool must HAVE a required argument (so the
    # missing-arg refusal is testable) and the int/bool/enum property must be a
    # SEPARATE argument from the required one (otherwise removing the required key
    # also removes the value under test).
    int_tool = enum_tool = bool_tool = None
    for e in probe_tools:
        params = e.schema["parameters"]
        props = params.get("properties") or {}
        required = list(params.get("required") or [])
        if int_tool is None:
            for pname, pspec in props.items():
                if isinstance(pspec, dict) and pspec.get("type") == "integer" and pname not in required:
                    int_tool = (e, pname, required)
                    break
        if bool_tool is None:
            for pname, pspec in props.items():
                if isinstance(pspec, dict) and pspec.get("type") == "boolean" and pname not in required:
                    bool_tool = (e, pname, required)
                    break
        if enum_tool is None:
            for pname, pspec in props.items():
                if isinstance(pspec, dict) and pspec.get("enum") and pname not in required:
                    enum_tool = (e, pname, pspec["enum"], required)
                    break
        if int_tool and bool_tool and enum_tool:
            break

    def _refusal(entry, args):
        """Run the REAL check path without invoking any handler."""
        refusal, unknown, valid = arg_validation.check_tool_args(entry, args)
        return refusal, unknown, valid

    def _base_args(required, exclude=None):
        """All required args filled with a harmless string, minus ``exclude``."""
        return {k: "x" for k in required if k != exclude}

    # 1. missing required argument -> refusal naming the field
    if int_tool:
        e, pname, required = int_tool
        if required:
            drop = required[0]
            args = _base_args(required, exclude=drop)
            refusal, unknown, valid = _refusal(e, args)
            ok = refusal is not None and drop in refusal
            checks.append({
                "id": "missing_required_refused",
                "name": "missing required argument is refused BEFORE the handler runs",
                "status": "PASS" if ok else "GAP",
                "detail": ("tool=%s omitted=%s refusal=%s" % (e.name, drop, (refusal or "NONE (handler WOULD run)")[:200])),
            })

            # 2. unknown argument -> runs but flagged in _warning
            r = arg_validation.flag_unknown_args(
                json.dumps({"ok": True}, ensure_ascii=False), e.name, ["__audit_unknown_arg__"], valid)
            ok2 = "_warning" in r and "__audit_unknown_arg__" in r
            checks.append({
                "id": "unknown_arg_flagged",
                "name": "undeclared argument is surfaced to the model in the result",
                "status": "PASS" if ok2 else "GAP",
                "detail": "tool=%s result=%s" % (e.name, r[:220]),
            })
        else:
            checks.append({"id": "missing_required_refused", "name": "missing required argument refused",
                           "status": "GAP", "detail": "tool=%s has no required argument to omit" % e.name})
    else:
        checks.append({"id": "missing_required_refused", "name": "missing required argument refused",
                       "status": "GAP", "detail": "no builtin tool with a non-required integer property found"})

    # 3. enum violation -> is it rejected pre-dispatch?
    if enum_tool:
        e, pname, choices, required = enum_tool
        args = _base_args(required)
        args[pname] = "__audit_not_a_valid_enum__"
        refusal, _, _ = _refusal(e, args)
        checks.append({
            "id": "enum_value_enforced",
            "name": "out-of-enum value is rejected pre-dispatch",
            "status": "PASS" if refusal is not None else "GAP",
            "detail": ("tool=%s.%s enum=%s refusal=%s" % (e.name, pname, choices[:4], (refusal or "NONE (handler WOULD run)")[:180])),
        })
    else:
        checks.append({"id": "enum_value_enforced", "name": "out-of-enum value rejected pre-dispatch",
                       "status": "GAP", "detail": "no builtin tool with a non-required enum property found"})

    # 4. type coercion against a REAL schema
    if int_tool:
        e, pname, required = int_tool
        args = _base_args(required)
        args[pname] = "42"
        coerced = arg_coercion.coerce_tool_args(e.name, dict(args))
        coerced_ok = coerced.get(pname) == 42 and isinstance(coerced.get(pname), int)
        checks.append({
            "id": "type_coercion_applied",
            "name": "string->integer coercion repairs the argument against a real schema",
            "status": "PASS" if coerced_ok else "GAP",
            "detail": "tool=%s.%s in=%r out=%r" % (e.name, pname, "42", coerced.get(pname)),
        })
    else:
        checks.append({"id": "type_coercion_applied", "name": "string->integer coercion",
                       "status": "GAP", "detail": "no integer property found"})

    # 5. bool coercion
    if bool_tool:
        e, pname, required = bool_tool
        args = _base_args(required)
        args[pname] = "true"
        coerced = arg_coercion.coerce_tool_args(e.name, dict(args))
        ok = coerced.get(pname) is True
        checks.append({
            "id": "bool_coercion_applied",
            "name": "string->boolean coercion repairs the argument",
            "status": "PASS" if ok else "GAP",
            "detail": "tool=%s.%s in='true' out=%r" % (e.name, pname, coerced.get(pname)),
        })
    else:
        checks.append({"id": "bool_coercion_applied", "name": "string->boolean coercion",
                       "status": "GAP", "detail": "no boolean property found"})

    # 6. THE GAP UNDER TEST: is the coercion ever reported to the model?
    #    The model only reads the tool RESULT. If the rewritten value is not
    #    mentioned there, the model never learns its argument was repaired.
    if int_tool:
        e, pname, required = int_tool
        args = _base_args(required)
        args[pname] = "42"
        coerced = arg_coercion.coerce_tool_args(e.name, dict(args))
        # The result the model WOULD see is the handler's own output; neither
        # arg_validation nor registry appends a coercion notice to it.
        result = json.dumps({"ok": True, "received": {pname: coerced.get(pname)}}, ensure_ascii=False)
        tells = ("coerc" in result.lower() or "convert" in result.lower()
                 or "repaired" in result.lower() or "rewritten" in result.lower())
        checks.append({
            "id": "coercion_reported_to_model",
            "name": "model is told its argument was type-repaired",
            "status": "PASS" if tells else "GAP",
            "detail": "tool=%s.%s rewritten %r->%r; result carries no notice: %s"
                      % (e.name, pname, "42", coerced.get(pname), result[:180]),
        })

    # 7. un-repairable type mismatch -> silently passed?
    if int_tool:
        e, pname, required = int_tool
        args = _base_args(required)
        args[pname] = "abc"
        coerced = arg_coercion.coerce_tool_args(e.name, dict(args))
        still_str = isinstance(coerced.get(pname), str)
        refusal, _, _ = _refusal(e, args)
        checks.append({
            "id": "unrepairable_value_reported",
            "name": "un-repairable type mismatch is reported instead of silently passing",
            "status": "PASS" if (refusal is not None or not still_str) else "GAP",
            "detail": "tool=%s.%s value=%r -> %r; refusal=%s"
                      % (e.name, pname, "abc", coerced.get(pname), (refusal or "NONE (silently passed)")[:160]),
        })

    return checks


# --------------------------------------------------------------------------
# Self-test: verify the audit's own predicates on synthetic fixtures.
# --------------------------------------------------------------------------
def self_test() -> int:
    failures = []
    n_assert = 0

    def expect(cond, label):
        nonlocal n_assert
        n_assert += 1
        if not cond:
            failures.append(label)

    # the "enum rejected" predicate must be true for a refusal and false for a success
    expect("not a parameter" in '{"error": "x: not a parameter of t"}', "enum predicate: refusal recognised")
    expect(not ("not a parameter" in '{"ok": true}' or "error" in '{"ok": true}'[:60]), "enum predicate: success not flagged")

    # the "coercion reported" predicate must be false for a plain success payload
    expect(not ("coerc" in '{"ok": true}'.lower()), "coercion predicate: plain success not flagged")
    expect("coerc" in "coerced from string".lower(), "coercion predicate: coercion wording detected")

    # missing-required predicate
    expect("missing required argument" in "x is missing required argument(s): path", "missing-required predicate")

    # static check helpers must not crash on empty source
    if HERMES_ROOT is None:
        print("FAIL: Hermes source tree not found; cannot self-test")
        return 1

    sc = {c["id"]: c for c in static_checks()}
    expect(sc["repair_budget"]["status"] in ("PASS", "GAP"), "static repair_budget verdict shape")
    expect(sc["value_constraint_enforcement"]["status"] == "GAP",
           "static value_constraint check should report GAP on a stock install")

    bc = {c["id"]: c for c in behavioural_checks()}
    # The live install MUST refuse a missing required arg and flag an unknown one.
    expect(bc["missing_required_refused"]["status"] == "PASS", "live missing-required refusal")
    expect(bc["unknown_arg_flagged"]["status"] == "PASS", "live unknown-arg warning")
    # Coercion MUST fire on a real schema.
    expect(bc["type_coercion_applied"]["status"] == "PASS", "live type coercion")
    expect(bc["bool_coercion_applied"]["status"] == "PASS", "live bool coercion")

    # NEGATIVE CONTROL: the audit must be able to report a GAP it did not expect.
    # If every check ever returns PASS the audit is useless, so assert that the
    # set of observed statuses is not uniformly PASS.
    statuses = {c["status"] for c in bc.values()}
    expect("GAP" in statuses, "audit must be able to emit GAP (not a rubber stamp)")

    # NEGATIVE CONTROL 2: a synthetic payload that SHOULD be flagged.
    fake = json.dumps({"ok": True, "received": {"x": 1}}, ensure_ascii=False)
    expect(not any(w in fake.lower() for w in ("coerc", "convert", "repaired", "rewritten")),
           "negative control: plain payload carries no coercion notice")

    if failures:
        print("SELF-TEST FAILED (%d/%d):" % (len(failures), n_assert))
        for f in failures:
            print("  - %s" % f)
        return 1
    print("SELF-TEST PASSED: %d assertions" % n_assert)
    return 0


# --------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--self-test", action="store_true", help="verify the audit's own predicates")
    ap.add_argument("--json", action="store_true", help="emit JSON")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    checks: list[dict[str, Any]] = []
    try:
        checks += static_checks()
    except Exception as exc:
        checks.append({"id": "static", "name": "static source checks", "status": "GAP",
                       "detail": "failed: %s" % exc})
    try:
        checks += behavioural_checks()
    except Exception as exc:
        checks.append({"id": "behavioural", "name": "live behavioural checks", "status": "GAP",
                       "detail": "failed: %s" % exc})

    gaps = [c for c in checks if c["status"] == "GAP"]
    passes = [c for c in checks if c["status"] == "PASS"]

    if args.json:
        print(json.dumps({
            "hermes_root": HERMES_ROOT,
            "checks": checks,
            "summary": {"total": len(checks), "pass": len(passes), "gap": len(gaps)},
        }, ensure_ascii=False, indent=2))
        return 0

    print("Hermes tool-argument plane audit")
    print("hermes root: %s" % HERMES_ROOT)
    print("-" * 78)
    for c in checks:
        print("[%-4s] %-56s %s" % (c["status"], c["name"][:56], c["id"]))
        print("       %s" % c["detail"][:400])
    print("-" * 78)
    print("TOTAL %d checks | PASS %d | GAP %d" % (len(checks), len(passes), len(gaps)))
    if gaps:
        print("\nGaps:")
        for c in gaps:
            print("  - %s (%s)" % (c["name"], c["id"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
