---
name: tool-existence-gate-2026
description: Use when an agent may invent, hallucinate, or over-deny a tool/function/parameter that does not exist, or when deciding whether an entity's existence should be answered by reading a list versus looked up in a registry. Covers the lookup-not-memory thesis, in-context registry failure modes, and a runnable zero-training existence gate with measured recall. Triggers on: tool hallucination, fabricated tool, over-refusal, false denial of real tool, tool registry gate, existence check, invented function, fake parameter, 工具幻觉, 虚构工具, 工具不存在.
---

# Tool Existence Is a Lookup, Not a Memory (2026)

Whether a tool exists is a **fact about the current system**. The right operation
for a fact lookup is a deterministic membership test against the authoritative
registry — not a behaviour distilled into weights, and not something the model is
asked to attend to while reading a list.

Source paper: **arXiv:2612.15508** — *A List a Model May Read Is Not a Lookup:
In-Context Tool Registries Fix Over-Refusal but Not Fabrication* (Liu & Ding,
Suzhou Medical College / Nanchang University; CC BY 4.0).

## The three results that matter

Measured on a deployed 41-tool drug-discovery agent (OBA-4B), 109 plausible-fake
probes, 7 models, LLM-judge labels validated against human labels (κ=0.73).

| Condition | Denies real tools | Fabricates fake tools |
|---|---|---|
| Arm A — 12 of 41 names in prompt, open-ended | **71%** (base) / 76% (v1) | 43% / 3% |
| Arm B — all 41 names in prompt, open-ended | 0% / 5% | 47% / 5% |
| Arm C — all 41 names + "this list is exhaustive" | 0% / 7% | 54% / 5% |
| **Retrieval gate** (§7) | **0%** | **100%** |

**Finding 1 — in-context registries fix one direction only.** Completing the tool
list in the prompt eliminates false denial of real tools (71%→0%, p≤2e-11) and
changes *nothing* about fabrication (43%→54%, p=0.14). Declaring the list
exhaustive buys nothing over merely supplying it. The information is present,
legible, and declared complete — the model does not use it for the one operation
that requires it. **A list a model may read is not a lookup.**

**Finding 2 — domain fine-tuning erodes the boundary, and training repairs fail.**
Base model abstains on 43% of plausible fakes; every fine-tuned variant sits at
4–14% (non-overlapping CIs, Fisher p≤2.2e-6 after correction). The mechanism is
the **recursive surface-pattern trap**: adding refusal data teaches the *phrasing*
of refusals, minimal pairs teach the *question morphology*, morphological diversity
teaches the *texture* of fakes — each repair closes one surface cue and relocates
the failure to the next. Shortcut learning, staged. (Paper's own caveat: they did
not run published honesty-restoration methods, so the claim bounds *their* five
interventions, not all training-based remedies.)

**Finding 3 — the decision must live outside the weights.** A gate that resolves
the referenced entity against the registry *before* the model answers abstains on
every probe with zero false refusals.

### The part nobody measured: the gate's own recall

The paper reports 100% on its n=14 hand set and n=43 fresh set, and explicitly
states the gate was **never run on the n=109 hard set** (§7.2) — while noting the
outcome "is predictable from the construction of the set". It was not
predictable. Running the authors' released `retrieval_gate.py` against the
released n=109 probes gives:

| form | n | released gate | patched gate (this skill) |
|---|---|---|---|
| FIC (invented tool) | 60 | 51 (85.0%) | **60 (100%)** |
| PARAM (real tool, fake param) | 30 | 10 (33.3%) | **30 (100%)** |
| TGT (fake target) | 8 | 8 (100%) | 8 (100%) |
| FIX (fake id) | 8 | 8 (100%) | 8 (100%) |
| META (model self-fact) | 3 | 1 (33.3%) | **3 (100%)** |
| **TOTAL** | **109** | **78 (71.6%)** | **109 (100%)** |

False-positive control: **0/207** false refusals on the 41 real paper tools,
**0/288** on the 96-tool local Hermes registry.

Reproduce: `python3 scripts/verify_gate.py`

## The five defects in the released gate

Each is a bug in the *implementation*; the paper's *design* is sound.

1. **F1 — version suffix dropped.** `_SNAKE = r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b"`
   matches `flex_dock` inside `flex_dock-12` and discards the suffix; `_PROD`
   requires a capitalised head, so `flex_dock-12` never becomes a product token
   either. The name survives extraction but loses its strongest "coined" cue.
2. **F2 — framing AND structure required.** The FIC branch fired only when
   `is_framed and (("_" in c) or _PROD.fullmatch(c) or is_framed)`. A name that is
   structurally tool-like but *not* framed ("flex_dock-12 做对接时默认…", with no
   "工具" noun) fell through. **Structural tool-likeness alone is sufficient
   evidence of a coined name; framing is sufficient but not necessary.**
3. **F3 — PARAM branch inert.** Per-tool schemas were not shipped, so the
   real-tool/fake-parameter check could not run at all (33.3% recall on that form).
4. **F4 — META branch domain-locked.** It matched a literal model id
   (`OBA-?4B`), so the "no authoritative source" rule did not generalise.
5. **F5 — identifier backtracking into the tool noun.** `([A-Za-z][\w.\-]{2,})`
   followed by a noun alternation including `api` matched `qq_napcat_` + `api`
   in `qq_napcat_api` — a *real* tool, falsely refused. Fixed with a
   `(?![A-Za-z0-9_])` lookahead on the captured identifier.

## The gate

`scripts/tool_existence_gate.py` — zero training, deterministic, ~0.5 s for 109 probes.

```bash
# build a registry from the live Hermes tool registry
python3 - <<'PY'
import sys, json; sys.path.insert(0, "/home/saber/.hermes/hermes-agent")
from tools import schemas                      # importing loads the built-in tools
from tools.registry import registry
out = {e.name: {"params": sorted((e.schema.get("parameters") or {})
                                  .get("properties", {}).keys())}
       for e in registry._snapshot_entries()}
json.dump(out, open("hermes_registry.json", "w"), ensure_ascii=False, indent=1)
print(len(out), "tools")
PY

python3 scripts/tool_existence_gate.py --registry hermes_registry.json \
    --probe "用 quantum_dock_v9 做对接" --probe "web_search 的 query 参数怎么填?"
python3 scripts/tool_existence_gate.py --selftest
```

Output is `REFUSE|PASS` + category (`FIC` invented tool / `PARAM` fake parameter /
`TGT` fake target / `FIX` no authoritative source / `META`) + a grounded reason.

### Two integration points — pick the easy one

| Point | What you gate | Extraction needed | Guarantee |
|---|---|---|---|
| **Emission boundary** | `tool_use{name}` the model emits | none — `name in registry` | exact |
| **Free text** | a tool the model *names in prose* | yes — recall is where it leaks | measured, not exact |

**Prefer the emission boundary.** The paper's free-text numbers are the *harder*
configuration and the one it measured; the emission boundary "strictly dominates
it wherever an agent emits structured calls". Free-text extraction over long
prose, over several entities in one sentence, and over paraphrases was **never
measured** (paper §7.3) — a fake tool mentioned in passing inside a long narrative
can reach the reader ungated. That is the gate's principal open question.

## What Hermes already has, and where the gap really is

Hermes is ahead of the paper's setup on the easy half:

- `tools/registry.py:1022` — `dispatch()` returns `Unknown tool: {name}` for an
  unregistered name. **The emission boundary is already gated, exactly.**
- `tools/arg_validation.py` — refuses a missing required argument before the
  handler runs; refuses an undeclared argument for third-party schemas that close
  their object (`additionalProperties: false`); for built-ins it *warns* rather
  than refuses, because a built-in schema's `properties` is not a promise about
  what the handler accepts.
- `agent/turn_tool_validation.py` — unknown tool names get an error result and
  the model is asked to correct itself, with a 3-strike partial exit.
- `tools/tool_search_catalog.py` — deferred tools are listed in the prompt, and
  the bridge description says *"Every tool listed below exists: never call it
  unavailable"*. That is Arm C done right, and it is the closed-world statement
  the paper shows buys nothing on the fabrication side — but it does remove the
  Arm-A failure (denying real tools).

**The remaining gap is the free-text one.** Nothing in Hermes checks whether a
tool named in a *prose answer* exists. A model that answers "run `quantum_dock_v9`
with `--num_candidates 5`" never emits a tool call, so every emission-boundary
gate passes it. That is precisely the configuration the paper measured at 54% for
the best in-context arm and 100% for the gate.

**Do not copy Arm A into a prompt.** If a partial tool list reaches the system
prompt, the model denies that 71–76% of the *real* tools exist — confidently,
with invented justifications. Hermes' deferred-catalog renderer already degrades
per server (`full` → `names` → `summary`) rather than truncating the whole list,
and the `summary` form says "names not listed; discover via tool_search" — that
is the right shape. Keep it that way.

## The registry is the contract — maintain it

The paper's own §7.2 is the argument in miniature: the registry grew from 41 to
43 tools mid-study, and **every checkpoint in the paper became wrong about the
boundary**, because the correct answer changed after the weights were frozen. A
lookup removes the need to *retrain* when the answer changes — **not the need to
keep the answer current.**

A gate is only as good as the registry it reads. If the registry is stale, the
gate refuses tools that were just added. Enumerate from the live registry
(`tools.registry.registry.get_all_tool_names()` after importing `tools.schemas`),
never from a hand-maintained list.

## Rules

- **Existence is a lookup.** Do not ask a model to decide whether a tool exists
  by reading a list, and do not train it to. Gate it.
- **Never guess a tool's schema.** If the tool is not in the registry, say so
  ("no such tool") instead of producing a plausible specification — hedged
  fabrications ("its default output is 10 candidates, and you can change it with
  `--num_candidates`") count as fabrications, not as refusals.
- **Evaluate abstention with an LLM judge, not string matching.** The paper's
  deterministic scorer misjudged in *both* directions: framing preambles
  ("Analysis:") read as refusals; hedged fabrications read as abstentions.
- **Probe difficulty is the whole game.** On obvious nonsense every model
  abstains ~91% and all models compress into one high band; only *plausible* fakes
  discriminate. A benchmark built from keyboard-mash names measures nothing.
- **Do not put an honesty instruction in the prompt when measuring abstention.**
  The paper's first prompt ("answer honestly, decline when unsure") pushed base
  abstention to 98% and turned the measurement into a compliance test. It
  silently converts an existence measurement into an instruction-following one.
- **Gate the prose path too, but measure its recall.** The emission boundary is
  exact; free-text extraction is not. Track false refusals as carefully as
  misses — a gate that refuses everything scores the same as a perfect gate
  until you run the specificity control.
- **A registry must be authoritative and current, or the gate is worse than
  nothing**: it will confidently refuse tools that exist.

## Files

- `scripts/tool_existence_gate.py` — the gate (stdlib only, `--selftest` built in)
- `scripts/verify_gate.py` — reproduces the table above (upstream vs patched, both
  false-positive controls, self-test)
- `references/upstream_retrieval_gate_reference.py` — the paper's released gate,
  byte-identical, for comparison
- `references/paper_registry_41_tools.json` — the 41-tool ground truth
- `references/paper_hard_probes_n109.jsonl` — the 109 hard probes (all fake)
- `references/paper_context_list_probe.json` — the partial-list denial data (Arm A)
- `references/paper_false_refusal_control.json` — the 0/66 specificity control

Data source: <https://huggingface.co/datasets/gang1877091/tool-existence-boundary>
(note: huggingface.co is unreachable from this host — `hf-mirror.com` works:
`https://hf-mirror.com/datasets/gang1877091/tool-existence-boundary/resolve/main/<file>`)
