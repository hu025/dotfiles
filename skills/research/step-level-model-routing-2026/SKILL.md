---
name: step-level-model-routing-2026
description: Use when routing each LLM call in an agent loop to a cheaper model, choosing model tiers per step, or auditing whether model-routing config is actually live. Covers per-step routing vs query-level, OSC/upside scoring, cascade vs pre-generation, trajectory-aware labels, and dead-config detection. Triggers on: step-level routing, model routing, cascade, cheap model routing, tier assignment, FrugalGPT, RouteLLM, OSC, routing audit.
---

# Step-Level Model Routing (2026)

Per-call model selection inside an agent loop. The unit of decision is **one LLM
call inside a trajectory**, not one user query.

## The one governing fact

> A step's routing decision is not an independent query. Routing step *t* to a
> weaker model degrades the context step *t+1* receives, so per-step quality
> is not decomposable.

This is the whole reason step-level routing exists. A query-level router
applied per-step throws away the signal that makes the decision correct.

## Why per-step, and what the numbers say

AgentRouter (ICML 2026, arXiv:2609.22951) measured a 4-tier pool on 2,400
held-out agent trajectories (18,720 step decisions, 4-12 steps each):

| Method | Quality vs frontier-only | Cost reduction | Routing overhead/step |
|---|---|---|---|
| Frontier-only | 100.0% | – | 0 ms |
| RouteLLM (per-step) | 94.2% | 31.4% | 3 ms |
| FrugalGPT cascade | 96.8% | 44.1% | 48 ms |
| DAAO (trajectory-level VAE) | 98.1% | 36.2% | 22 ms |
| Budget-Aware (binary frontier/8B) | 95.6% | 52.7% | 8 ms |
| **AgentRouter (4-tier classifier)** | **97.3%** | **71.8%** | **4.7 ms** |

Per-tier routing accuracy: minimal tier 91.2%, efficient 84.7%, frontier
82.1%, mid-range 76.4% (the "needs mid-range reasoning vs. could be a 70B"
boundary is genuinely ambiguous).

Only **14.2% of steps need a frontier model**, yet those steps eat **48.3%**
of cost. The tail is where the money is.

### Independently recomputed — and the paper's table does not reconcile

Recomputing Table 2's cost shares from the paper's own stated tier prices
(GPT-4o $15/M out, GPT-4o-mini $2.40/M, Llama-3-70B $0.88/M, Llama-3-8B
$0.18/M) and its own step fractions gives **71.8 / 17.5 / 8.6 / 2.1 %**, not
the published **48.3 / 24.1 / 16.8 / 10.8 %**. No input:output token ratio
reconciles them — the best fit across all ratios still misses by 47pp summed.
Solving the published shares against the published prices implies the cheapest
tier consumes **7.5× more tokens per step than the frontier tier**, which is
not credible for format/extract steps.

**Treat the 71.8% headline as directionally right but numerically unverified.**
The *shape* of the finding reproduces cleanly: frontier-only vs. mixed-tier
gives **80-83%** cost reduction under any token mix, so the order of magnitude
holds. What does not hold is the specific per-tier cost breakdown, and any
cost-share figure quoted from that table should be re-derived, not cited.

This does not weaken the design conclusions — the tier *distribution* (14.2%
frontier) and the *asymmetric loss* are the load-bearing parts, and both are
independent of the cost arithmetic.

## The five features that carry the decision

Extracted at routing time, before the call:

1. `f_type` — task type ∈ {PLAN, REASON, RETRIEVE, GENERATE, FORMAT, VERIFY}.
   **Dominant signal: removing it costs 12.3 accuracy points and drops cost
   reduction to 54.2%.**
2. `f_depth` — reasoning depth ∈ [0,1] from clause count and multi-hop
   indicators ("compare", "synthesize across", "evaluate whether"). −7.1 pts.
3. `f_ctx` — context-window utilization, ratio of accumulated input tokens to
   the target model's context limit. −4.8 pts. **The only feature needing
   trajectory state** — features 1-4 come from the step spec alone.
4. `f_tool` — tool-call count {0, 1, 2+}. −3.2 pts.
5. `f_format` — output constraint {FREE, STRUCTURED, CODE, JSON}. −2.1 pts.

A 12M-parameter feedforward classifier (256/128 hidden, ReLU, 4-class
softmax) suffices. Retraining after a model-pool change costs <2 GPU-hours.

## The label rule that makes it work

Label step *t* with the **minimum adequate tier**: the cheapest tier whose
quality on that step is within **2%** of the frontier tier's quality.

**Dependency-aware labelling:** label step *t* *assuming steps 1..t−1 were
already routed to their minimum adequate tiers.* Labelling in isolation
produces a classifier that assumes uniformly frontier-quality context it will
never see.

## The asymmetric loss

```
L = L_CE + λ · Σ_t max(0, k_pred(st) − k_label(st))²      λ = 0.3
```

Penalises **over**-provisioning (routing higher than needed) less than
**under**-provisioning. Deliberate: the router should err toward the more
capable model when uncertain, buying quality at modest cost. This is why
most tier-2 errors are upgrades to tier 1 rather than downgrades to tier 3.

## Fallback is the safety net, not the strategy

Execute the routed trajectory, evaluate end-to-end quality. If it falls below
the threshold (97% of frontier-only), **re-execute the failed steps with the
frontier model**. In practice fallback fires on **<4% of trajectories**.

This inverts the usual instinct: don't verify each step individually (you
can't observe per-step correctness in most agent tasks). Verify the
trajectory, then repair.

## Cascade vs pre-generation — the latency trade

**Cascade** (FrugalGPT, BARGAIN): run weak first, escalate on a signal from
its output. Needs a weak call plus a wait on **every** query. FrugalGPT
measured 48ms routing overhead per step.

**Pre-generation** (ARoute, arXiv:2611.13209): decide the model from the query
alone, before any call. One call, no sequential delay — ARoute completes a
batch up to **2.8× faster** than cascades, and at matched cost beats the
strongest baseline by **4.1 points on average, up to 11.9**.

ARoute's scoring rule is the transferable piece:

```
S(x) = P(only-strong-correct | x) / (predicted_cost_strong(x) − predicted_cost_weak(x))
```

Route to strong iff `S(x) ≥ τ`. Note the **denominator is predicted
incremental cost**, not raw cost: between two queries with the same
probability of benefit, the one whose upgrade costs a tenth as much buys ten
times the expected gain per dollar. Output length is unknown until after
generation, so incremental cost must be estimated from the query alone —
and it varies **29×** between the 10th and 90th percentile on the same task.

### OSC is not learnable from generic preference data

*Only-strong-correct* (weak wrong, strong right) is the only outcome that
justifies an upgrade. It is common, but:

- RouteLLM's score ranks a random OSC query above a random non-OSC query only
  **45-61%** of the time, against **50%** for random ordering.
- The weak model's own confidence does not find it either.

**Generic preference data is near-useless for routing.** You need
task-specific paired records: run both models on a sample, judge each answer
under the task's own criterion. n=50 paired records is enough, and the
acquisition cost (2 calls + 2 judgments per record) is charged against the
budget in every comparison.

The `g=-1` outcome (strong replaces a correct weak answer) occurs on only
0.1-5.4% of queries — too rare for a small sample, so most score functions
ignore it.

### Where the gain actually comes from (ARoute ablations)

- Two heads on one frozen encoder: OSC probability (linear) + per-model
  generation cost (small net). One embedding serves both predictions.
- Small is not a compromise: **once the paired-call acquisition cost is
  charged against the budget, a smaller sample is the better choice.**
- Strong model as label oracle recovers most of the benefit when the task
  provides no judgments at all.

## Budget mechanics that actually bind

**MeterRouter** (arXiv:2611.34327) and **ProgRouter** (arXiv:2608.25992)
cover the multi-agent / workflow-step case:

- **MeterRouter** jointly picks role, backbone LLM, incoming edges, and
  termination per query under a monetary budget. Because a call's cost is
  known only after it runs, it meters each call before the next decision.
  Reported: 82% lower cost than the strongest MAS router, and it stays on the
  accuracy-cost Pareto frontier. Ablations: **graph construction accounts for
  most of the gain** (fixing topology costs 7.03-7.51 accuracy points, more
  than twice the drop from using a single backbone); RL on allocation alone
  still reaches the frontier.
- **ProgRouter** adds a budget-aware penalty that grows with how much of the
  task budget is already spent, so the same model carries a larger penalty
  later in the workflow. Removing it drops performance to 87.8%. Small models
  can be *more* expensive than large ones — weak capacity triggers repeated
  redispatch to recover from intermediate failures (Gemma 4 31B consumed up
  to 26,276 J on MATH-500).

**Precompute the affordable set.** MeterRouter's rule: an agent's floor cost
is `c_in·T + c_out·q_min`; only backbones whose floor cost fits the remaining
budget are feasible. Never route to a model you cannot afford.

**Price elasticity is real and measurable.** MeterRouter: as one backbone's
price rises 0.1× → 10×, its share of first-agent assignments goes 92.1% → 23%
→ **0.0%**. A router trained on yesterday's prices is not stale by default —
it is stale exactly when prices move.

## Benchmark: what a step-level router must be measured on

**TwinRouterBench** (arXiv:2605.18859) is the reference standard:

- **Static track**: 970 router-visible prefixes from 520 instances across
  SWE-bench, BFCL, mtRAG, QMSum, PinchBench. Deterministic arithmetic over
  tier labels, trajectory membership, and token costs. **No online
  evaluator-side LLM judge.**
- **Dynamic track**: live SWE-bench Verified execution, success = official
  resolution predicate + realized API spend.
- Labels are **execution-verified**, not judged: downgrade a step, run the
  whole trajectory, accept iff it still passes **and** the LLM-call count does
  not increase.

Two protocol details worth copying:

1. **Sequential-locking downgrade search.** At step *i*, locked steps keep
   their tiers, future steps use the strong tier, candidates tried cheapest
   first. This reduces the naive `|T|^N` grid to `O(|T|·N)` trials *and*
   guarantees later prefixes contain actual degraded outputs.
2. **Verify tiers as pools, not single models.** A tier label should mean
   *the pool can solve this step*. In a SWE-bench last-step audit, the
   3-model cascade recovered **28 of 33** downgradeable labels versus **15 of
   33** under single-model probing. Single-representative search is too
   brittle.

**Do not use a frontier LLM as the router.** In TwinRouterBench's Claude Opus
4.6 diagnostic, a single-template LLM router predicted "high" for only **7 of
147** verified-high SWE-bench steps and failed **every** SWE trajectory. A
trained classifier on execution-verified labels beat every LLM-router policy
they tried.

## Cross-framework generalisation is still open

AgentRouter trains on LangGraph and CrewAI trajectories; testing on AutoGen
(unseen framework) shows **6-9% accuracy degradation**, though cost reduction
still reaches 58%. Don't assume a router transfers across orchestration
frameworks without measuring.

AgentRouter also assumes the step sequence is known or estimable at routing
time. Fully online agents whose future steps are generated dynamically fall
outside the scope.

## Failure modes to design against

| Failure | Signal | Response |
|---|---|---|
| Cheap step corrupts later context | Later steps degrade | Dependency-aware labels; trajectory-level fallback |
| Router over-provisions | Cost reduction < expected | Check `f_type` coverage first (dominant signal) |
| Generic preference router | OSC ranking ≈ 50% | Build paired task-specific records |
| Cascade latency | 48ms/step overhead | Pre-generation routing |
| Price drift | Router keeps buying a now-expensive tier | Re-price; measure share-vs-price elasticity |
| Small model triggers redispatch | More steps than frontier-only | Count dispatch steps, not just token cost |

**Tier-switching frequency is a real cost.** Median **3.2 tier transitions per
trajectory**, p95 **7** for 8-step trajectories. Providers charging per-call
initialisation beyond per-token cost will feel this.

## Hermes audit — three routing surfaces, only one is live

Measured on this machine (Hermes v1.0.4, commit 3158e077, 2026-12-16):

| Config key | Live? | Evidence |
|---|---|---|
| `model.default` / `model.provider` | **LIVE** | `agent/plugin_llm.py:440` → `_read_main_model` |
| `auxiliary.<task>` | **LIVE** | `gateway/run.py:1867`, `hermes_cli/credential_lifecycle.py:128` |
| `fallback_providers` | **LIVE** | `hermes_cli/fallback_config.py` → `get_fallback_chain` |
| `provider_routing` | **LIVE** | `cron/scheduler.py:2350` (`only`/`ignore`/`order`/`sort`) |
| `smart_model_routing` | **DEAD** | feature removed upstream |
| `fallback_base_model_routing` | **DEAD** | no consumer in any source file |

### `smart_model_routing` was removed upstream — the local config is a lie

`agent/smart_model_routing.py` existed and was **deleted upstream in commit
`424e9f36b0` (2026-04-19, PR #12732, "refactor: remove smart_model_routing
feature")**, which is an ancestor of local HEAD (v1.0.4, 2026-12-14). The
commit removed 195 lines of implementation plus the docs section in
`website/docs/integrations/providers.md`.

Consequences on this machine:

- `config.yaml` still sets `smart_model_routing.enabled: true` with
  `max_simple_chars: 200`, `max_simple_words: 40`, and
  `cheap_model: MiniMax-M3.1-Flash` — **and `cheap_model` is the same model as
  `model.default` anyway**, so even if it were live it would be a no-op.
- The official docs still describe the feature. The docs are for an older
  version; the local tree is not.
- The key survives in `hermes_cli/config.py:932` only as an
  `_EXTRA_KNOWN_ROOT_KEYS` entry — a list of roots "valid on disk but
  intentionally absent from DEFAULT_CONFIG". **Being accepted by the config
  validator is not evidence a key does anything.**

### How to tell a live routing key from a dead one

Do not trust the config file, the docs, or the validator's acceptance of the
key. Check for a consumer:

```bash
cd ~/.hermes/hermes-agent && git grep -n "<config_key>" -- '*.py' \
  | grep -v '^hermes_cli/config.py' \
  | grep -v '^hermes_cli/setup_quick.py' \
  | grep -v '^tests/'
```

Empty output = dead key. Non-empty = find where it is read and confirm the
call path.

And confirm the live surface end-to-end with the runtime probe (this is the
authoritative check — it exercises the actual chain builder):

```bash
cd ~/.hermes/hermes-agent && .venv/bin/python -c "
import sys; sys.path.insert(0,'.')
from hermes_cli.config import load_config_readonly
from hermes_cli.fallback_config import get_fallback_chain
for e in get_fallback_chain(load_config_readonly()):
    print(' ', e.get('provider'), '/', e.get('model'), '/', e.get('base_url'))
"
```

On this machine this prints `minimax/DeepSeek-Flash` and `minimax/MiniMax-M4`
(the real fallback chain) — while `fallback_base_model_routing.tiers` in the
same config file declares 13 tiers that nothing reads.

### What this machine should actually do

The real routing surface is three fields, not the tier table:

1. `model.default` — the main model.
2. `auxiliary.*` — per-task side models (compression, title, curator, …).
   **This is the actual cheap-model mechanism**: route the cheap work here.
3. `fallback_providers` — the failover chain.

Per-step cost control for this box is therefore better done by (a) moving
auxiliary tasks to the cheaper model, (b) keeping the `auxiliary.compression`
model's context window ≥ the main model's (a smaller context makes Hermes
compress at 20% of main capacity instead of 55% — see the
`kv-cache-compaction-2026` skill), and (c) using `provider_routing` for
provider-level failover, not for per-step model selection.

**Per-step heterogeneous model routing is not implemented in Hermes.** There
is no hook that chooses a model per LLM call inside a trajectory — `model` is
resolved once per agent construction. Anyone claiming Hermes does per-step
routing is reading the removed feature's docs.

## Sources

- AgentRouter (ICML 2026): https://arxiv.org/abs/2609.22951
- ARoute: https://arxiv.org/abs/2611.13209
- MeterRouter: https://arxiv.org/abs/2611.34327
- ProgRouter: https://arxiv.org/abs/2608.25992
- TwinRouterBench: https://arxiv.org/abs/2605.18859
- Resample-or-Reroute (budget split between resampling and rerouting): https://arxiv.org/abs/2607.08665
- Cascade routing (theory): https://arxiv.org/abs/2410.10347
- Hermes upstream removal: `424e9f36b0` (PR #12732)
