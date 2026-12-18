#!/usr/bin/env python3
"""Capability-scope audit for a Hermes Agent install.

Checks the four least-privilege planes that the 2026 capability-scoping
literature (SkillScope / CapScope / SnapClaw / MiniScope / ALARA) says an
agent runtime must have, and reports which are ENFORCED, INFORMATIONAL, or
ABSENT in THIS install. Every finding is read from the real source tree, so
the report reflects the install, not the paper.

Planes checked
  1. skill-declared scope   : SKILL.md `allowed-tools:` — is it enforced or informational?
  2. child tool surface     : can a delegated child be narrowed below the parent's toolsets?
  3. ambient authority      : do delegated children inherit the parent's approval grants?
  4. escalation ceiling     : can a child escalate to a toolset/tool the parent does not have?

Usage:
    python3 capability_scope_audit.py [--hermes-home DIR] [--json] [--quiet]

Exit codes:
    0  audit ran; no ABSENT plane that the install claims to have
    1  at least one plane is ABSENT or INFORMATIONAL (i.e. a real gap)
    2  the audit could not run (install not found)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

# ── Plane verdicts ────────────────────────────────────────────────────────────
ENFORCED = "ENFORCED"
INFORMATIONAL = "INFORMATIONAL"
ABSENT = "ABSENT"
PARTIAL = "PARTIAL"


def _find_hermes_home(explicit: str | None) -> Path:
    """Locate the Hermes install (the repo holding tools/ and approval/)."""
    if explicit:
        p = Path(explicit).expanduser()
        if p.is_dir():
            return p
        raise SystemExit(f"--hermes-home not a directory: {p}")
    candidates = [
        Path.home() / ".hermes" / "hermes-agent",
        Path.home() / "dotfiles" / "hermes-agent",
        Path("/home/saber/.hermes/hermes-agent"),
    ]
    for c in candidates:
        if (c / "approval" / "gate.py").is_file() and (c / "tools").is_dir():
            return c
    # Fall back to a shallow search under ~/.hermes.
    root = Path.home() / ".hermes"
    if root.is_dir():
        for child in sorted(root.iterdir()):
            if (child / "approval" / "gate.py").is_file():
                return child
    raise SystemExit("Hermes install not found (looked for approval/gate.py + tools/)")


class Auditor:
    def __init__(self, home: Path):
        self.home = home
        self.findings: list[dict] = []

    def add(self, plane: str, verdict: str, detail: str, evidence: str = "") -> None:
        self.findings.append(
            {
                "plane": plane,
                "verdict": verdict,
                "detail": detail,
                "evidence": evidence,
            }
        )

    # ── Plane 1: is a skill's declared `allowed-tools:` actually enforced? ─────
    def plane_skill_declared_scope(self) -> None:
        """`allowed-tools:` is REQUIRED frontmatter per the Agent Skills spec.
        The question is not whether it is parsed but whether it gates anything.

        The install-time guard maps findings to a verdict, and a verdict maps to an
        install decision (INSTALL_POLICY x VERDICT_INDEX). A 'low' finding can
        never raise the verdict on its own, so `allowed-tools:` cannot gate an
        install and cannot gate a RUNTIME action either (nothing reads the value
        at dispatch time). Enforcement would require a runtime check, and there
        is none: the only non-test readers of the key are a type check and the
        informational scan pattern.
        """
        guard = self.home / "tools" / "skills_guard.py"
        plugins = self.home / "hermes_cli" / "agent_plugins.py"
        evidence = []

        runtime_reader = False
        type_check_only = False
        severity = ""

        if guard.is_file():
            text = guard.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"\(r'[\^]?allowed-tools[^\n]*\n?[^\n]*", text)
            if m:
                line = m.group(0).strip()
                vm = re.search(r'"(low|medium|high|critical)"', line)
                severity = vm.group(1) if vm else ""
                evidence.append(f"skills_guard.py: {line[:160]}")
        if plugins.is_file():
            ptext = plugins.read_text(encoding="utf-8", errors="replace")
            type_check_only = "allowed-tools must be a string" in ptext
            if type_check_only:
                evidence.append('agent_plugins.py: only rejects a non-string "allowed-tools" value')

        if not evidence:
            self.add(
                "skill-declared-scope",
                ABSENT,
                "No `allowed-tools:` handling found in the install.",
                "",
            )
            return

        informational = severity in ("low", "") or type_check_only
        if informational:
            self.add(
                "skill-declared-scope",
                INFORMATIONAL,
                "SKILL.md `allowed-tools:` is parsed and TYPE-CHECKED but never enforced. "
                f"skills_guard.py emits it as a '{severity or 'unknown'}'/informational finding (a low "
                "severity can never raise the install verdict), agent_plugins.py only rejects a non-string "
                "value, and NOTHING reads the declared scope at tool-dispatch time. "
                "A skill can declare a narrow scope and still act with full ambient authority.",
                " | ".join(evidence),
            )
            return
        self.add(
            "skill-declared-scope",
            ENFORCED,
            f"`allowed-tools:` is emitted as a '{severity}' finding by the install-time guard, so it "
            "can affect the install verdict.",
            " | ".join(evidence),
        )

    # ── Plane 2: can a delegated child be narrowed below the parent? ─────────
    def plane_child_tool_surface(self) -> None:
        """A least-privilege runtime must let a parent narrow a child's tools.
        Hermes CAN narrow (`allowed_toolsets` intersects with the parent's set),
        but `delegation.inherit_mcp_toolsets` (default true) re-adds every MCP
        toolset, silently defeating a narrowing that omitted MCP.
        """
        cfg = self.home / "agent" / "subagents" / "toolsets.py"
        if not cfg.is_file():
            self.add("child-tool-surface", ABSENT, "agent/subagents/toolsets.py not found.")
            return
        text = cfg.read_text(encoding="utf-8", errors="replace")
        has_narrow = "child_toolsets = [t for t in toolsets if t in expanded_parent]" in text
        re_adds_mcp = "_get_inherit_mcp_toolsets()" in text and "_is_mcp_toolset_name" in text
        if not has_narrow:
            self.add(
                "child-tool-surface",
                ABSENT,
                "A delegated child cannot be narrowed below the parent's toolsets.",
                cfg.name,
            )
            return
        if re_adds_mcp:
            self.add(
                "child-tool-surface",
                PARTIAL,
                "Narrowing exists (allowed_toolsets is intersected with the parent's set), BUT "
                "delegation.inherit_mcp_toolsets (default true) RE-ADDS every parent MCP toolset to the "
                "child, so a narrowing that omitted MCP is silently widened back. "
                "Set delegation.inherit_mcp_toolsets: false to make narrowing effective.",
                " | ".join(
                    [
                        "toolsets.py: child_toolsets = [t for t in toolsets if t in expanded_parent]",
                        "toolsets.py: _get_inherit_mcp_toolsets() -> re-add MCP toolsets",
                    ]
                ),
            )
            return
        self.add(
            "child-tool-surface",
            ENFORCED,
            "A delegated child's toolsets are intersected with the parent's set and MCP is not re-added.",
            cfg.name,
        )

    # ── Plane 3: do delegated children inherit the parent's approval grants? ──
    def plane_ambient_authority(self) -> None:
        """The core CapScope claim: authority must not be ambient across agents.
        Hermes delegates run the child in `contextvars.copy_context().run(...)`
        with the PARENT's approval session key, so an 'always' approval granted
        to the parent is honoured for the child.
        """
        gate = self.home / "approval" / "gate.py"
        child_run = self.home / "agent" / "subagents" / "child_run.py"
        if not gate.is_file():
            self.add("ambient-authority", ABSENT, "approval/gate.py not found.")
            return

        gate_text = gate.read_text(encoding="utf-8", errors="replace")
        # The permanent allowlist is a process/config-global set, not per-session.
        permanent_is_global = bool(
            re.search(r"def _permanent_set\(\)", gate_text)
        ) and "_permanent_approved_by_home" in gate_text
        # The approval lookup takes a session_key but consults a global set.
        consults_global = "if any(alias in permanent for alias in aliases)" in gate_text

        child_evidence = ""
        if child_run.is_file():
            cr = child_run.read_text(encoding="utf-8", errors="replace")
            copies = "contextvars.copy_context()" in cr
            child_evidence = (
                "child_run.py: executor.submit(contextvars.copy_context().run, ...) "
                "-> child inherits the parent's contextvars (approval session key)"
                if copies
                else "child_run.py: no contextvars.copy_context() found"
            )
            if copies:
                self.add(
                    "ambient-authority",
                    INFORMATIONAL,
                    "Delegated children run under the PARENT's approval session key "
                    "(contextvars.copy_context()), so a session-scoped 'always' approval granted to the "
                    "parent is honoured for the child. The permanent allowlist "
                    "(config `command_allowlist`) is process-global and is not session-scoped at all, so it "
                    "applies to every child unconditionally. There is no per-child capability set: authority "
                    "is ambient across the delegation boundary.",
                    f"approval/gate.py: is_approved(session_key, pattern_key) consults the global permanent set | {child_evidence}",
                )
                return
            # No context inheritance found: the child may still be ambient via the
            # GLOBAL permanent allowlist, which is not session-scoped at all.
            self.add(
                "ambient-authority",
                PARTIAL,
                "The child does not inherit the parent's contextvars (no contextvars.copy_context() in "
                "child_run.py), so session-scoped approvals do not cross the boundary. BUT the permanent "
                "allowlist (config `command_allowlist`) is a process-global set consulted by "
                "is_approved() regardless of session, so it applies to every child unconditionally. "
                "Per-child capability sets still do not exist.",
                f"approval/gate.py: _permanent_set() is process-global (no session argument) | {child_evidence}",
            )
            return

        self.add(
            "ambient-authority",
            ABSENT,
            "agent/subagents/child_run.py not found — the delegation child path could not be inspected.",
            "",
        )

    # ── Plane 4: is there a ceiling on a child's escalation? ─────────────────
    def plane_escalation_ceiling(self) -> None:
        """A child must not be able to acquire authority the parent lacks."""
        lifecycle = self.home / "agent" / "subagent_lifecycle.py"
        if not lifecycle.is_file():
            self.add("escalation-ceiling", ABSENT, "agent/subagent_lifecycle.py not found.")
            return
        text = lifecycle.read_text(encoding="utf-8", errors="replace")
        ceiling_ok = "would broaden parent permissions" in text
        per_tool_blocked = "Per-tool blocking is not supported" in text
        # Whether the MCP hole actually exists is a property of the TOOLSETS
        # resolver, not of this file — read it there instead of assuming.
        mcp_hole = self._mcp_readd_enabled()
        if not ceiling_ok:
            self.add(
                "escalation-ceiling",
                ABSENT,
                "No check that a child cannot exceed the parent's authority.",
                lifecycle.name,
            )
            return
        if mcp_hole:
            self.add(
                "escalation-ceiling",
                PARTIAL,
                "A requested toolset set that would BROADEN the parent's permissions is rejected "
                "(SubagentLifecycleError), so there IS a ceiling. But per-tool blocking is unsupported by "
                "design (narrowing is only expressible at toolset granularity), and "
                "delegation.inherit_mcp_toolsets re-adds the parent's MCP toolsets to the child — so the "
                "ceiling has a hole for every MCP toolset.",
                "subagent_lifecycle.py: 'Requested toolsets would broaden parent permissions.' | "
                "agent/subagents/toolsets.py: MCP toolsets re-added to the narrowed child",
            )
            return
        self.add(
            "escalation-ceiling",
            ENFORCED,
            "A child cannot request a toolset set that broadens the parent's permissions, and MCP is "
            "not re-added behind the narrowing.",
            "subagent_lifecycle.py: 'Requested toolsets would broaden parent permissions.'",
        )

    def _mcp_readd_enabled(self) -> bool:
        """Whether the child toolset resolver re-adds the parent's MCP toolsets.

        Reads the resolver source AND the effective config, so a config that
        turns the re-add off is reported as no hole.
        """
        resolver = self.home / "agent" / "subagents" / "toolsets.py"
        if not resolver.is_file():
            return False
        text = resolver.read_text(encoding="utf-8", errors="replace")
        if "_get_inherit_mcp_toolsets" not in text:
            return False
        # Effective config value (default True per hermes_cli/config_defaults.py).
        try:
            from hermes_cli.config import load_config_readonly

            cfg = load_config_readonly().get("delegation") or {}
            if isinstance(cfg, dict) and "inherit_mcp_toolsets" in cfg:
                from utils import is_truthy_value

                return bool(is_truthy_value(cfg.get("inherit_mcp_toolsets"), default=True))
        except Exception:
            pass
        return True

    # ── Plane 5: does the install have an explicit least-privilege concept? ──
    def plane_least_privilege_documented(self) -> None:
        """Is any of this written down where the AGENT will read it?

        A cloud-IAM skill saying "least privilege" is NOT agent-side least privilege.
        Require an agent-context term in the SAME file, and exclude the vendored
        red-teaming corpus (it is cloud/K8s security, not agent-authority).
        """
        skill_dirs = [
            Path.home() / "dotfiles" / "skills",
            Path.home() / ".hermes" / "skills",
        ]
        privilege_terms = ("least privilege", "least-privilege", "capability scop", "capability boundar")
        agent_terms = (
            "agent", "skill", "tool call", "toolset", "subagent", "sub-agent",
            "delegat", "mcp", "prompt injection",
        )
        hits = []
        for d in skill_dirs:
            if not d.is_dir():
                continue
            for md in d.rglob("SKILL.md"):
                rel = str(md)
                # Vendored cloud/K8s security corpus: "least privilege" there means IAM.
                if "red-teaming" in rel or "mukul975" in rel:
                    continue
                try:
                    t = md.read_text(encoding="utf-8", errors="replace").lower()
                except OSError:
                    continue
                if any(n in t for n in privilege_terms) and any(a in t for a in agent_terms):
                    hits.append(rel)
        if hits:
            self.add(
                "least-privilege-documented",
                ENFORCED,
                f"{len(hits)} agent-facing skill document(s) state a least-privilege / capability-scoping rule.",
                "; ".join(hits[:4]),
            )
        else:
            self.add(
                "least-privilege-documented",
                ABSENT,
                "No agent-facing skill document states a least-privilege / capability-scoping rule "
                "(cloud-IAM and K8s red-team skills excluded: their 'least privilege' is about IAM, "
                "not about agent authority). The agent therefore has no written rule to consult when a "
                "skill or sub-agent asks for more authority than the task needs.",
                "; ".join(str(d) for d in skill_dirs),
            )

    def run(self) -> list[dict]:
        self.plane_skill_declared_scope()
        self.plane_child_tool_surface()
        self.plane_ambient_authority()
        self.plane_escalation_ceiling()
        self.plane_least_privilege_documented()
        return self.findings


def render_text(findings: list[dict], home: Path) -> str:
    order = {ENFORCED: 0, PARTIAL: 1, INFORMATIONAL: 2, ABSENT: 3}
    lines = [
        "Hermes capability-scope audit",
        f"install: {home}",
        "",
    ]
    for f in sorted(findings, key=lambda x: (order.get(x["verdict"], 9), x["plane"])):
        lines.append(f"[{f['verdict']:<13}] {f['plane']}")
        for chunk in _wrap(f["detail"], 92):
            lines.append(f"    {chunk}")
        if f["evidence"]:
            for chunk in _wrap("evidence: " + f["evidence"], 92):
                lines.append(f"    {chunk}")
        lines.append("")
    return "\n".join(lines)


def _wrap(text: str, width: int) -> list[str]:
    import textwrap

    return textwrap.wrap(text, width=width) or [""]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hermes-home", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    home = _find_hermes_home(args.hermes_home)
    auditor = Auditor(home)
    findings = auditor.run()

    if args.json:
        print(json.dumps({"install": str(home), "findings": findings}, ensure_ascii=False, indent=2))
    elif not args.quiet:
        print(render_text(findings, home))

    verdicts = {f["verdict"] for f in findings}
    if ABSENT in verdicts:
        return 1
    if INFORMATIONAL in verdicts or PARTIAL in verdicts:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
