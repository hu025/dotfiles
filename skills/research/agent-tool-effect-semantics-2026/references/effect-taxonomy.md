# Effect Taxonomy, Transactional Runtimes, and the Open-Source Landscape

## 1. The four-tier taxonomy

The tier is not a risk score. It answers one question: **what may the
orchestrator do when the workflow fails?**

### `read_only`
No external state change. Executes immediately; logged for audit; skipped on
rollback. Safe to retry (nothing to duplicate).

### `reversible`
A **direct inverse** exists: `create_ticket ↔ delete_ticket`,
`set_status ↔ restore_status`, `reserve_inventory ↔ release_reservation`.
Optional `pre_fetch` captures the prior state before the mutation, so the
inverse can restore fields rather than merely deleting.

Rollback behaviour: run the inverse tool, in LIFO order.

### `compensatable`
A **business-level undo** exists: `create_charge ↔ create_refund`,
`create_invoice ↔ void_invoice`, `open_ticket ↔ close_ticket`.

Rollback behaviour: run the compensating action, in LIFO order, with
exponential-backoff retry and a dead-letter fallback.

The distinction from `reversible` is not cosmetic. Compensation is *another
tool call against a third-party API* — it can fail, it can be partially
applied, and it creates a **new record** rather than erasing the old one.
Voiding an invoice does not erase it; it produces a voided invoice, and the
audit trail shows both. Compensation also carries a **cost**: refundable
purchases with fees, API calls that consume rate limits. Atomix names this
middle class *reversible-with-cost*.

### `irreversible`
Real-world effect with no undo: emails sent, money transferred, pages
published, messages posted, rows deleted. Execution must be **deferred** until
commit (staged in an outbox, returning a synthetic receipt to the agent) or
**gated** behind explicit human approval.

Rollback behaviour: the staged call is discarded cleanly — the external API is
never called. If it was already released, there is nothing to undo.

## 2. Two orthogonal axes that are often wrongly collapsed

The catalog (arXiv:2609.15397) is explicit that the five dimensions of an L0
operation are **not reducible to a single reversible/irreversible scale**:

- **idempotence** — increment commutes but is *not* idempotent; delete *is*
  idempotent but does *not* commute.
- **invertibility** — can it be undone?
- **externalization timing and control** — when does it become visible, and can
  that be controlled?
- **determinism** — black-box LLM-backed tools can be nondeterministic.
- **commutativity** — and crucially this one is **relational**, a property of
  *pairs* of operations, often conditional on state (escrow-style).

So a tool can be reversible-but-not-idempotent, idempotent-but-not-commutative,
or deterministic-but-not-reversible. Collapsing these into one flag loses the
information the tier is supposed to carry.

A second distinction worth keeping separate: **bufferable** vs
**externalized**. "Bufferable" means the effect can be delayed until commit
(local file writes, in-memory state). "Externalized" means it must execute
immediately (remote APIs, distributed stores — and even some local-but-permanent
actions like deletion or printing). Bufferable-ness is about *locality and
timing*, not about reversibility. Using the word "local" here is the trap the
paper warns about.

## 3. Atomix: frontier-gated commit (arXiv:2602.14849)

Atomix is the reference runtime for progress-aware transactional semantics.
Its abstractions:

- **Artifacts** carry `(epoch, trace_id)`.
- **Effects** describe a tool call's side-effect: resource scope, idempotency
  key, compensation handler.
- **Frontiers** encode progress per resource.
- **Transactions** group effects so they commit or abort together.

### The commit rule

A transaction commits only when **every resource it touches has advanced its
frontier to at least the transaction's epoch**. Frontiers start at 0; epochs
start at 1. A transaction at epoch `e` can commit when `frontier(r) >= e` for
all resources `r` in scope — meaning all tool calls with epoch `<= e` have
completed.

This yields **per-resource serialization without global locking**: if Agent A
(epoch 5) and Agent B (epoch 6) touch the same resource, B cannot commit until
A finishes. Agents touching disjoint resources proceed in parallel.

Frontier advancement strategy depends on the workflow shape: sequential runs
advance after each call; speculation waits for all branches; DAGs wait for
predecessors; distributed settings use the minimum completed epoch across
agents.

### The abort rule

Compensations execute in **reverse dependency order**. Failed compensations
retry with exponential backoff (up to three attempts); unresolved effects are
logged for operator follow-up.

### Abort outcomes are tagged per effect

This is a detail worth borrowing: Atomix does not report a single transaction
outcome. It tags each effect:

- **clean** — compensation succeeded.
- **leaked** — Atomix released an irreversible effect before the abort decision.
- **unresolved** — compensation failures, residue from reversible-with-cost
  effects, missing compensation handlers.
- **partial-commit** — multiple gated irreversibles where one release
  succeeded and a later one failed after retry exhaustion.

Abort fires on: tool failure, compensation failure, pre-commit veto,
losing-branch selection, late post-seal effects, or **stale read** (a waiting
transaction whose observed scope an earlier-epoch commit has updated).

### Measured results

WebArena, OSWorld, and τ-bench, with **30% per-call fault injection** on real
infrastructure. Four modes: Tx-Full, CR (checkpoint-rollback), No-Frontier,
No-Tx.

| Mode | WebArena (%) | OSWorld (%) |
|---|---|---|
| Tx-Full | 57.2 ± 6.7 | 37.0 ± 8.8 |
| CR | 53.2 ± 4.3 | 37.1 ± 5.1 |
| No-Frontier | 7.8 ± 2.0 | 0.5 ± 0.5 |
| No-Tx | 3.3 ± 2.4 | 0.0 ± 0.0 |

τ-bench: Tx-Full 53.5%, CR 41.0%, No-Frontier 7.7%, No-Tx 0.0%. Tx-Full
recovered **110 of 186** retried faults (59%).

Other microbenchmarks:
- **Speculation isolation** — bufferable-store benchmark: Tx-Full eliminates
  transient contamination (0% vs 100% for all baselines). File-write
  benchmark: Tx-Full leaks **zero** files from aborted branches; baselines
  leak 40 files across 20 tasks.
- **Contention** — 100% correct final state on shared-resource scenarios
  (disjoint writes, shared counter, read-write conflict, write-write
  conflict) with similar throughput to No-Frontier.
- **Irreversible gating** — over 600 runs / 1,200 expected emails: Tx-Full
  leaked 0, No-Tx leaked 1,200, and No-Tx also produced 151 duplicates.
- **Overhead** — transactional bookkeeping adds microseconds per step,
  < 0.01% of tool latency. Speculation commit latency scales with branch count:
  K=2 → 97µs total, K=16 → 1,025µs (p99 23,198µs).
- **Retry budget** — largest gain is 0→1 retry (+90pp for Tx-Full); diminishing
  returns after 3. **max retries = 3 is a reasonable default.**
- **Fault-rate sweep** — the advantage holds at fp=0.05 and fp=0.10, so it is
  not an artifact of the stress test.

### Important caveats from the paper itself

- **Mock vs real.** Mock success 78–100% vs real 37–57%. The gap reflects
  LLM-side limitations (stochasticity, browser/GUI state drift, network
  timeouts), not transaction overhead.
- **Frontier gating does not improve success rates under speculation** (77.3%
  vs 77.7%, overlapping CIs). Its value is safety, not success: 50% fewer
  conflicts and zero external contamination.
- **Frontiers give marginal benefit on short sequential tasks, more on long
  multiturn ones** (τ-bench: 12pp gap over CR).
- **Limitations:** single-process library, in-memory deduplication (not
  crash-safe), tool-specific compensation handlers rather than global
  snapshots, no distributed deployment, no security/authentication, and scope
  enforcement left to deployment.
- **Safety over liveness:** partitions or crashes stall frontiers rather than
  producing inconsistency. If an agent hangs without completing, the frontier
  stalls and subsequent transactions on that resource block — the orchestrator
  must enforce timeouts and advance frontiers for crashed branches.

## 4. Semantic ACID (arXiv:2608.13900)

"Agentic Transaction" reframes the four classical properties for agents:
**Semantic Atomicity**, **Semantic Consistency**, **Semantic Isolation**,
**Semantic Durability**. Effects become visible only if all required
operations and postconditions succeed; otherwise all recoverable effects are
rolled back or compensated.

The instantiation worth borrowing for agent-shaped work: treat each
**exploration–execution–validation cycle** as a semantic transaction unit with
commit-or-retry semantics, plus **validated effect-only commits** and
test-driven transactional skill hubs. The traces this produces enable faithful
reconstruction of execution environments and version-aware failure recovery.

## 5. Open-source implementations

### `txunwind` (Apache-2.0, PyPI, alpha 0.1.0, Python 3.11+)

An MCP proxy and/or a thin Python SDK that sits between an agent and its
tools. Sits on top of Hermes: `txunwind proxy --config txunwind.yaml -- npx -y @your/mcp-server`.

- **WAL** records pre-state; **transactional Outbox** holds irreversible
  effects; **LIFO** unwind; **DLQ** with backoff retry.
- Decorators: `@txunwind.undo(delete_issue)` for reversible,
  `@txunwind.defer` for irreversible. Context manager `with txunwind.transaction():`.
- `Saga` class for full control, including `dry_run=True` which pauses in
  `awaiting_approval` until reviewed and committed.
- YAML manifest with `tier:`, `pre_fetch:`, `compensate_with:`,
  `execution_mode: defer_until_commit`, and `unclassified_policy: deny`
  (fail-closed — unknown tools cannot mutate silently).
- 8 presets (GitHub, Linear, Stripe, Slack, Gmail, Notion, Jira, HubSpot)
  with server-prefixed aliases and glob matching.
- Secret redaction by default (API keys, Bearer tokens, JWTs, PII stripped
  before WAL persistence); fails closed on secret Outbox payloads; HTTP proxy
  binds strictly to `127.0.0.1`.
- Exposes `tx_begin`, `tx_diff`, `tx_commit`, `tx_rollback`, `tx_status`
  unless `--no-meta-tools`.
- Storage: zero-config SQLite WAL locally, optional Postgres, pluggable.

Stated limits: does not guarantee ACID across independent SaaS APIs;
compensation is another tool call, not a database rollback; cannot undo
irreversible effects after commit.

### Other projects in the same corner

`agent-saga` (PyPI 0.2.3) — typed compensation semantics plus a pre-flight
safety gate; supports boundary modes `session` / `explicit` / `none`, and a
separate recovery daemon that can unwind after the process itself dies.
Compensation failures are isolated so one failing connector does not block
the rest of them.

Also: SagaGate, ChronoMCP, mcp-saga, mcp-compensator. And `unwind`
(a spec'd reversibility layer) which surveys the MCP gateway landscape
(Docker MCP Gateway, MCPX/Lunar, Microsoft MCP Gateway, IBM ContextForge,
MCPJungle, Stacklok ToolHive, Envoy AI Gateway, agentgateway, Pomerium,
Lasso, MCPGuard, Obot, Operant, Bifrost, ToolMesh).

`SagaLLM` (arXiv:2503.11951, VLDB) integrates the Saga pattern with
persistent memory, automated compensation and independent validation agents
for multi-agent LLM planning.

## 6. The MCP annotation layer, honestly assessed

Current `ToolAnnotations` interface (2025-03-26 revision onward; same five
optional properties in the 2025-11-25 and 2026-07-28 revisions):

```typescript
interface ToolAnnotations {
  title?: string;
  readOnlyHint?: boolean;    // default: false
  destructiveHint?: boolean;  // default: true
  idempotentHint?: boolean;   // default: false
  openWorldHint?: boolean;    // default: true
}
```

Every property is a **hint**. The spec is explicit that annotations are not
guaranteed to faithfully describe tool behavior, and clients **must** treat
them as untrusted unless they come from a trusted server.

Rules worth internalising:
- `destructiveHint` and `idempotentHint` are meaningful **only** when
  `readOnlyHint` is `false`.
- `destructiveHint: false` means "only adds" — it does not mean "safe".
- `openWorldHint` is about where the tool reaches, and its output may carry
  untrusted content — so it matters *after* the call as much as before.
  "External" is deployment-dependent: outside a corporate network, or beyond
  the local machine.
- Per the MCP maintainers' own framing (blog post, 2026-03-16), the first
  three hints mostly answer a **preflight** question: should the client ask
  for confirmation? `openWorldHint` is different.

### Five open SEPs as of 2026-03

| SEP | Proposal | Status |
|---|---|---|
| #1913 | Trust and Sensitivity Annotations | Draft |
| #1984 | Comprehensive Tool Annotations for Governance/UX | Draft |
| #1561 | `unsafeOutputHint` | Proposal |
| #1560 | `secretHint` | Proposal |
| #1487 | `trustedHint` | Proposal |

The maintainers' evaluation questions for any new annotation: what client
behavior does it enable; does it need trust to be useful; could `_meta` handle
it instead; does it help reason about combinations; **is it a hint or a
contract?**

### The "lethal trifecta" interaction

Simon Willison's framing names three capabilities that, combined, create data
theft conditions: access to private data, exposure to untrusted content, and
the ability to externally communicate. MCP's mix-and-match model makes the risk
profile a property of the **session**, not of any single server. Annotations on
one tool cannot tell you whether the session as a whole is safe.

## 7. What to do with this

The practical consequence is a two-layer answer:

1. **The interface cannot give you the guarantees.** Plan for that: classify
   tools into tiers yourself, register inverses, and pick an outcome-resolution
   strategy per tool.
2. **Where the interface *can* help, use it.** `readOnlyHint` is genuinely
   useful for skipping confirmation on a trusted server's read tool;
   `idempotentHint` tells you retrying that call is safe; `destructiveHint`
   tells you to warn first.

But never treat hint #2 as a substitute for an idempotency key, and never
treat an absent hint as a safety guarantee.
