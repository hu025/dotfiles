# The External-Effect Anomaly Catalog (A1–A8)

Source: Trofimov & Novikov, *When Tool Calls Succeed but Workflows Fail:
Anomalies at the Agent-Tool Boundary*, arXiv:2609.15397 (14 Sep 2026).

## The effect-history model

The paper's core move is to separate **what happened in the world** from
**what the runtime observed**. A table-driven history records:

| Term | Meaning |
|---|---|
| `attempt(a, ℓ)` | attempt `a` of logical operation `ℓ` |
| `externalize(q, e)` | runtime action `q` produced external effect `e` |
| `externalize_ext(p, x)` | external party `p` produced `x` (not the runtime) |
| `cmp(c, a)` | compensating action `c` for attempt `a` |
| `neutralizes(c, e)` | `c` neutralized effect `e` |
| `dep(e₂ ← e₁)` | `e₂` was produced having observed `e₁` |
| `commute(e₁, e₂)` | the two effects commute on their shared resource |
| `commit(w)` / `abort(w)` | workflow `w` resolves |
| `observe(a, s)` | runtime's outcome for `a`: confirmed / failed / **unknown** |
| `Req(w)` | operations that `commit(w)` asserts took effect |
| `survives(e)` | `e` externalized and was never neutralized |

The critical distinction: **an effect either occurred or did not** — that is a
fact about the world. `unknown` is a state of the *runtime*. The anomalies
exist because effects may be irreversible and externally visible before the
runtime knows anything definitive.

## The three families

**Uncertainty (A1–A3)** — the runtime cannot confirm an outcome and must act
anyway. The family is *exhaustive by construction*: the runtime can re-issue,
commit as though it succeeded, or compensate. Waiting, querying, or escalating
produce no new history pattern until one of those three is taken. So there are
exactly three.

**Workflow (A4–A6)** — the structure of one execution. Fixed by how an
externalized effect relates to its resolution point: *survival* (A4),
*timing* (A5), *dependency* (A6).

**Interaction (A7–A8)** — the effect meets something outside its execution:
another execution writing the same resource (A7), or an external actor that
observes and reacts (A8). Note that A8's reacting party "may also sit outside
any contractual boundary" — it might itself be an agent workflow at a level
your boundary does not see.

## Worked examples

### A1 — Duplicated Effect
```
attempt(a1, pay_invoice)
externalize(a1, e1)      # payment goes through
observe(a1, unknown)     # no acknowledgement
attempt(a2, pay_invoice) # re-issued
externalize(a2, e2)
=> invoice paid twice
```
Non-determinism makes this worse: re-issuing may produce a *different* effect
rather than a duplicate. An idempotent re-issue prevents repeated
externalization. Determinism alone does not make re-issue safe — it only makes
semantic replay comparison meaningful.

### A2 — Missing Committed Effect
```
attempt(a1, pay_invoice)
observe(a1, unknown)
commit(Order)            # assumes success
=> required effect absent, yet committed
```
Narrow by construction: this is *not* the agent omitting a step (a planning
failure). It is a required effect absent from the committed history, caused by
resolving uncertainty optimistically. If failure were authoritatively known and
the workflow committed anyway, that would be a protocol error rather than a
boundary limitation.

### A3 — Orphaned Compensation
```
attempt(a1, pay_invoice)
observe(a1, unknown)
cmp(c1, a1)              # compensate blindly
externalize(c1, refund)
=> if a1 never externalized, refund is spurious
```
A1, A2, A3 are one family — same unknown outcome, three different reactions.
A1 and A2 show up in the final history; **A3 is a violation at the moment the
compensation is issued**. Even where the resulting state happens to be
correct, the action was taken without authoritative evidence.

This is where the agent setting departs from classical transaction
processing. In a database, an in-doubt outcome is *temporary*: participants
run a recovery protocol and resolve it. A third-party tool runs no such
protocol, so an unknown outcome stays unknown until the tool itself offers a
way out.

### A4 — Uncompensated Residue
```
attempt(a1, book_flight)
externalize(a1, e1)    # non-refundable ticket
abort(BookTrip)        # budget violated
cmp(c1, a1)            # cancellation attempted
NOT neutralizes(c1, e1)
=> survives(e1); money lost
```

### A5 — Premature Externalization
```
effect(send_offer)     # letter goes out
NOT resolved(Hire)     # approval pending
abort(Hire)            # approval denied
=> send_offer preceded resolved(Hire)
```
A5 is **profile-relative**: it is not a violation under `compensation-safe`
execution, which may externalize early and compensate later. It is the pattern
that `speculation-safe` execution excludes by staging or gating.

### A6 — Contaminated Speculation
```
effect(reserve_room R) [b1]
dep(send_invites <- reserve_room R) [b2]
effect(send_invites) [b2]  # invites name R
commit(b2)                 # b2 wins
abort(b1); cmp(reserve_room R)
=> b2 announced R, which no longer survives
```
The contamination is **causal, not about reversibility**. This is the
effect-world analogue of a dirty read: reading uncommitted state that is later
rolled back. The harm (invitations already sent naming a released room) arises
even if the invitations themselves were reversible.

### A7 — Conflicting Externalization
```
effect(publish U1 on S) [w1]  # from base B
effect(publish U2 on S) [w2]  # also from base B
NOT dep(U2 <- U1); NOT dep(U1 <- U2)
NOT commute(U1, U2)
=> outcome depends on interleaving
```
Unlike A6 there is no dependency — neither observed the other. Commutativity
*excludes* the anomaly. Invertibility does not exclude it but makes it
*repairable* (a versioned reversible resource lets the loser be rolled back and
re-applied). Mediation prevents the race by ordering access.

### A8 — Phantom Compensation
```
externalize(a1, e)       # offer sent
externalize_ext(S, x)    # supplier acts on it
dep(x <- e)
cmp(c1, a1)              # offer withdrawn
neutralizes(c1, e)
survives(x)              # supplier action stands
=> offer retracted; the reaction is not
```
The dependent effect `x` is exogenous: no runtime attempt produced it and no
compensation reaches it. This separates A8 from A6, where the surviving effect
is managed.

## Safety guarantee profiles

| Profile | Excludes | Achievable when |
|---|---|---|
| `unknown-safe` | A1, A2, A3 | The tool can resolve outcomes authoritatively |
| `compensation-safe` | A4 | Every externalized effect is reversible with a correct handler |
| `speculation-safe` | A5, A6 | Effects can be staged or gated |
| `externally-mediated` | A7, A8 | The boundary admits mediation and visibility control |

`compensation-safe` is sometimes the best achievable profile: an agent
negotiating on a user's behalf cannot learn the counterparty's reaction without
sending an offer, so the action must precede the observation.

## The four guarantee boundaries

These are where **black-box invocation alone cannot provide a general
guarantee** — stronger guarantees require authoritative tool participation,
shared mediation, or visibility control.

1. **No authoritative outcome primitive → no unknown-safe and no
   compensation-safe.** Over an unreliable channel the runtime cannot learn in
   bounded time whether an effect took place. This is the classical
   *exactly-once barrier* at the agent–tool boundary. Re-issuing risks A1,
   committing risks A2, compensating risks A3, aborting without compensation
   risks A4. Waiting avoids the choice but gives up resolution.

2. **Non-commuting irreversible effects without a mediator admit no general
   conflict repair.** Without operation-specific reconciliation the runtime
   cannot transform the realized state into one corresponding to a serial
   order. Undo-and-reapply would be such a path, but irreversibility rules it
   out. What remains is prevention: mediation before unordered externalization,
   or gating conflicting calls until earlier ones commit.

3. **An open-world reaction ends the reach of compensation.** Once an outside
   actor has observed a released effect and acted, retracting the effect does
   not retract the reaction (A8). The only contract is preventive — visibility
   control *before* observation.

4. **Several irreversible effects on different tools cannot be released
   atomically above the tool layer.** A crash between releases leaves a partial
   externalization. Committing risks A2; aborting leaves residue (A4). This is
   the classical atomic-commitment problem and needs tool-side prepare/commit
   participation.

## The MCP census (Section 5)

Snapshot of the official MCP registry on 2026-07-27: 59,625 entries, 18,688
distinct servers (latest version each). 9,454 exposed no remote endpoint and
were out of scope; 9,234 remote targets were probed anonymously via
`tools/list`. 4,838 returned at least one tool, yielding **98,291 tools**
(median 11 per server). No tool was called.

| Measurement | Value |
|---|---|
| Serialize at least one annotation field | 74.0% |
| Serialize all four fields | 61.7% |
| Dominant signature (read-only, non-destructive, idempotent, open-world) | 39.9% of tools |
| No annotation at all | 26.0% |
| Top three signatures combined | 75.8% |
| Median dominant signature per emitting server | 79.4% of its tools |
| `destructiveHint` set (on any tool) | 65.8% |
| `destructiveHint` *applicable* (tool is not read-only) | 12.9% |
| `destructiveHint` true on a non-read-only tool | 3.1% |

Note the method caveat: the census reads the boundary **as declared**, not as
implementations behave. Tools may enforce stronger semantics internally than
any annotation surfaces — but that safety is unusable to a runtime that only
sees the interface.

### Table 4 — expressibility of each capability

| Boundary capability | In MCP annotations |
|---|---|
| A1 authoritative convergence | Limited: idempotence hint only |
| A2 authoritative outcome; atomic participation | No |
| A3 outcome resolution before compensating | No |
| A4 residue prevention or neutralization | No |
| A5 pre-externalization observation/control | No |
| A6 dependency observability; commit control | No |
| A7 shared-resource coordination | No: externality only |
| A8 control of external observability | No |

## Contract families

The capabilities fall into three reusable families, and the granularity
matters:

- **Uncertainty** needs authoritative convergence on one logical outcome.
  Deduplication alone excludes A1 but does not resolve the outcome that A2 and
  A3 turn on.
- **Lifecycle control** (A4–A6) needs the workflow's invariants checkable
  before irreversible effects occur, compensation semantics for what a
  compensator requires and what counts as its success, and stable effect and
  resource identity afterwards. A *read-only quote* avoids externalization
  altogether; an *expiring hold* replaces the final effect with a provisional
  one whose visibility, expiry, and release semantics are declared. The unit
  protected is a **commit sphere** — the minimal set of effects that must
  become final together.
- **Coordination** (A7–A8) requires a different granularity. Idempotency,
  status, quote, and compensation are properties of a *single* operation;
  commutativity holds of a *pair* of operations on a resource and cannot be
  set by rules given to one agent — it must be declared at the resource.
  Visibility is likewise a property of the boundary: who may observe an effect
  before it is final.

## How current runtimes cover the catalog

| System | Coverage | Notes |
|---|---|---|
| ACRFence | unknown-safe partial (A1) | proposed; attack validated, not implemented |
| RAC | compensation-safe partial (A4) | no gating; no idempotency → A1–A3 unaddressed |
| Atomix | A1/A3 partial, compensation-safe, speculation-safe, externally-mediated partial | idempotent-known-outcome path; no crash-safe exactly-once; A2 gap on multi-effect release |
| Cordon | A1/A3 partial, compensation-safe, speculation-safe partial | idempotent tools; staged effects; task-scoped |
| CoAgent | externally-mediated partial (A7) | reordering prevents some conflicts; registered inverses enable repair; irreversibles gated |
| Shepherd | per-effect reversibility tiers; A7 observed | meta-agent substrate, not a runtime guarantee |

The paper's summary judgement: coverage "rests on runtime-owned declarations
(adapter-declared idempotency keys, reversibility annotations, registered
inverses, per-effect tiers) rather than a reusable shared contract; none
controls exogenous reactions (A8), and no system covers the full catalog."

## Out of scope

The paper explicitly places these outside the model so the catalog is not
mistaken for covering them: semantic planning errors (the agent booked the
wrong city); read-side anomalies; security and policy violations;
tool-contract misclassification (a tool declared reversible that is not);
intra-execution effect order (except insofar as it participates in A7); and
liveness failures.
