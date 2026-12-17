---
name: agent-tool-effect-semantics-2026
version: 1.0
description: Use when a multi-step agent workflow calls tools that change the outside world and one of those calls can fail midway. Covers the A1-A8 external-effect anomaly catalog, four-tier effect classification (read_only / reversible / compensatable / irreversible), Saga-style LIFO compensation, frontier-gated commit, and why retrying an unconfirmed side effect is unsafe.
trigger: side effect / side-effecting tool / transactional tool / saga / compensating action / rollback vs compensation / idempotency key / exactly-once / partial failure / residue / irrecoverable action / irreversible effect / tool effect semantics / MCP tool annotations
triggers:
  - side effect
  - side-effecting tool
  - transactional tool
  - tool effect semantics
  - saga pattern
  - compensating action
  - compensation vs rollback
  - idempotency key
  - exactly-once
  - partial failure
  - uncompensated residue
  - irreversible effect
  - irrecoverable action
  - retry safety
  - MCP tool annotations
  - readOnlyHint
  - destructiveHint
  - idempotentHint
  - openWorldHint
---

# Agent Tool-Effect Semantics

## Overview

A tool call that returns success tells you the *call* succeeded. It tells you
nothing about the *effect*: whether it externalized exactly once, whether it can
be undone, whether it happened before the workflow decided, or whether an outside
party already reacted to it. This skill models every side-effecting tool call
as a transactional effect with an explicit reversibility tier, and gives a
concrete catalog of the eight ways an agent workflow can end up inconsistent
even though every individual call returned "ok".

It does not teach you to install a transaction framework. It teaches you to
*classify* the tools you actually have and to know which guarantees you are
and are not getting.

**Sources** (read `references/` for detail):
- `arXiv:2609.15397` — Trofimov & Novikov, *When Tool Calls Succeed but
  Workflows Fail: Anomalies at the Agent-Tool Boundary* (the A1–A8 catalog).
- `arXiv:2602.14849` — Mohammadi et al., *Atomix: Timely, Transactional Tool
  Use for Reliable Agentic Workflows* (frontier-gated commit).
- `arXiv:2608.13900` — Sun et al., *Agentic Transaction: Towards ACID-Compliant
  Agent Systems* (semantic ACID reframing).

## When to Use

- A multi-step task calls tools that change the outside world (send, publish,
  pay, delete, create, post, upload) and one of those calls can fail midway.
- You are adding a retry to a side-effecting call and need to know whether
  retrying is safe.
- Two agents, or two branches of one agent, can touch the same resource.
- You are choosing between MCP servers / tools and need a question that
  discriminates better than "is it destructive?".
- A workflow aborts and you must decide what to undo, in what order, and what
  to declare unrecoverable.

**Don't use for:** read-only tool chains; pure local file edits inside one
transaction that you control end-to-end; anything where no external system
holds state.

## The Core Idea: Effect Tiers

Classify every side-effecting tool into exactly one tier. The tier determines
what the orchestrator is allowed to do when the workflow fails.

| Tier | Meaning | On failure |
|---|---|---|
| `read_only` | No external state change | Nothing to undo |
| `reversible` | A direct inverse exists (create↔delete, set↔restore) | Run the inverse |
| `compensatable` | A business-level undo exists (charge↔refund, issue↔void) | Run the compensation |
| `irreversible` | Real-world effect, no undo (email sent, money moved, page published) | **Cannot be undone** — must be gated or deferred |

Two tiers above are *not* a safety axis and must not be collapsed into one
"reversible / irreversible" flag. `reversible` and `compensatable` are
different because compensation is itself a tool call that can fail, and
because compensation creates a *new* record rather than erasing the old one
(voiding an invoice produces a voided invoice; the audit trail shows both).

## The Eight Anomalies

Every one of these occurs with all tool calls returning success.

| ID | Name | What goes wrong | Required capability | Expressible in MCP? |
|---|---|---|---|---|
| A1 | Duplicated | One logical action externalizes twice | Authoritative convergence on one outcome | Partial — idempotence hint only |
| A2 | Missing | Workflow commits but a required effect never happened | Authoritative outcome; atomic multi-effect release | No |
| A3 | Orphaned | Compensation runs against an *unknown* outcome, refunding a payment that never occurred | Outcome resolution before compensating | No |
| A4 | Residue | Aborted workflow leaves a surviving effect | Compensation declaration; staging | No |
| A5 | Premature | An effect that may not survive goes out before the workflow resolves | Pre-externalization observation or control | No |
| A6 | Contaminated | A committed effect depends on an effect from a branch that got aborted | Dependency observability; commit control | No |
| A7 | Conflicting | Two independent executions write a shared resource with no ordering | Shared-resource coordination | No |
| A8 | Phantom | An outside party reacts to an effect you later compensate | Control of external observability | No |

Measured over 98,291 tools in the official MCP registry (snapshot 2026-07-27),
**0 of 8 capabilities are fully expressible** in current tool annotations.

### The three that bite most often

**A3 (Orphaned) is the one people get wrong.** The runtime sent a payment, got
no acknowledgement, and compensated. If the payment *did* go through, you now
paid twice. If it *didn't*, you refunded money you never received. Under an
unknown outcome there is no safe action: re-issue risks A1, commit risks A2,
compensate risks A3, and aborting without compensation risks A4. The only exit
is a tool that can tell you what happened — a status endpoint, a durable
acknowledgement, or an idempotent re-issue that returns the original outcome.

**A5 (Premature) is the one you cannot design away.** If the agent must send
an offer to learn whether it is accepted, the send *must* precede the
observation. Full gating is unavailable. This is why `compensation-safe` is
sometimes the best achievable profile — you accept A5 and compensate later
rather than pretending you can stage it.

**A8 (Phantom) has no compensation path at all.** Once an outside actor has
observed your effect and acted, retracting your effect does not retract their
action. The only enforceable primitive is preventive: control whether and when
the effect becomes externally observable.

## Procedure

### Step 1 — Inventory the tools that actually write

Use the audit script to read this machine's MCP inventory and its annotations.
It never calls a tool; it only reads `tools/list`.

```bash
terminal(command="~/.hermes/hermes-agent/.venv/bin/python ~/dotfiles/skills/research/agent-tool-effect-semantics-2026/scripts/effect_semantics_audit.py --sample 40", timeout=240)
```

**Completion criterion:** you have a printed per-server table with tool counts
and effect tiers, and you know which servers declared nothing at all.

Local result (2026-12-17, 5 tools across 2 servers): `deepwiki` declares
**zero** annotations on 3 tools; `context7` declares all four on both of its
tools. A server that declares nothing is not thereby safe — every hint has a
default (`destructiveHint` defaults to `true`, `idempotentHint` to `false`,
`openWorldHint` to `true`), and MCP requires clients to treat annotations from
untrusted servers as untrusted. An absent hint is not a guarantee.

### Step 2 — Assign a tier to every side-effecting tool

For each tool the agent will call that changes external state, decide the tier
by hand. The script's automatic tiering is derived only from `readOnlyHint` +
`destructiveHint` + `idempotentHint`, which is a starting point, not an
answer — a tool marked `destructiveHint: false` may still be unrecoverable
without its prior state.

**Completion criterion:** every side-effecting tool in the plan has a tier and,
for `reversible`/`compensatable`, a named inverse or compensating action.

### Step 3 — Order compensations LIFO, and declare the gaps

Compensations run in **reverse dependency order**. Compensation is not
rollback: it is another tool call that can itself fail. Budget a retry budget
(3 attempts with exponential backoff) and a dead-letter path for compensations
that exhaust retries — a compensation failure that is silently swallowed leaves
you with a residue you believe you cleaned up.

**Completion criterion:** you have a written ordered list of compensations, and
you have explicitly listed which effects are *declared unrecoverable* rather
than pretending the plan is complete.

### Step 4 — Gate the irreversible ones

An `irreversible` effect must not fire until the workflow has decided to
commit. Two workable mechanisms:

- **Defer/stage** — hold the call in an outbox and flush it at commit; return a
  synthetic receipt to the agent so the workflow can proceed.
- **Pre-approval** — require a human confirmation before the call fires.

If neither is available, the honest classification is `compensation-safe`:
say so out loud rather than claiming the task is atomic.

**Completion criterion:** every `irreversible` effect has a named gate, or is
explicitly accepted as unguarded with the reason recorded.

### Step 5 — Do not retry an unknown outcome

Before enabling any retry on a side-effecting call, confirm the tool offers
**one** of: a status endpoint, a durable acknowledgement, or an idempotency
key. If it offers none, a retry is a coin flip between A1 and A2, and any
compensation afterwards is A3. The correct response is to *not* retry and to
surface the uncertainty, not to add a retry loop.

**Completion criterion:** every retried side-effecting call has a named
outcome-resolution mechanism, or is marked non-retryable.

## Quick Reference

```bash
# Audit this machine's MCP tool annotations against the A1-A8 catalog
python3 scripts/effect_semantics_audit.py
python3 scripts/effect_semantics_audit.py --json      # machine-readable
python3 scripts/effect_semantics_audit.py --sample 200
```

## Pitfalls

1. **`idempotentHint: true` is not an idempotency key.** It asserts the
   property but supplies no key, so you cannot re-issue safely and converge on
   the original outcome. Treat it as a hint, not a capability.
2. **Absent ≠ safe.** Every MCP hint has a default and untrusted servers may
   lie. `destructiveHint` defaults to `true`, so an omitted field means
   "assume destructive", not "assume harmless".
3. **Compensation is not rollback.** Voiding an invoice does not erase it — it
   creates a voided invoice. The audit trail shows both. Do not describe a
   compensated workflow as "rolled back".
4. **Retry is not idempotency.** A retry of a non-idempotent side-effecting
   call is A1 by construction.
5. **Do not compensate under an unknown outcome (A3).** Query the outcome
   first, or accept that you may double-apply.
6. **`openWorldHint` does not scope a resource.** It says the domain is open;
   it does not tell you *which* resource, so it cannot exclude A7.
7. **A6 contamination is causal, not about reversibility.** A committed branch
   that depends on an aborted branch's effect is broken even if the committed
   effect is itself perfectly reversible.
8. **Checkpoint rollback is not effect compensation.** Restoring a snapshot
   does not unsend an email. Snapshot mechanisms cover *state*, not *effects*.
9. **Do not treat an `awaiting_approval` dry-run as a live run.** Deferred
   calls return synthetic receipts; the agent sees success while nothing has
   actually happened yet.
10. **Distrust declared tiers.** A tool declared `reversible` that is not
    (misclassification) is itself a failure mode — the catalog explicitly
    excludes tool-contract misclassification from its scope, which means no
    runtime will catch it for you.

## Verification

- [ ] Audit script runs clean against this machine's MCP servers and prints a
      per-server table (`--json` parses as valid JSON).
- [ ] Every side-effecting tool in the current plan has an assigned tier.
- [ ] Every `reversible`/`compensatable` tool has a named inverse or
      compensating action, and the compensation order is written down.
- [ ] Every `irreversible` effect is gated, or its lack of a gate is recorded
      as a known, accepted risk.
- [ ] No side-effecting call is retried without a named outcome-resolution
      mechanism.
- [ ] The plan's own claims distinguish "compensated" from "rolled back".

## References

- `references/anomaly-catalog.md` — the A1–A8 catalog with worked examples and
  the four guarantee boundaries where black-box invocation cannot suffice.
- `references/effect-taxonomy.md` — the four-tier taxonomy, how Atomix's
  epoch/frontier commit gate differs from plain Saga compensation, and the
  measured results from the Atomix evaluation.
