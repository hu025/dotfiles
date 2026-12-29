#!/usr/bin/env python3
"""Zero-hit plane scanner: find candidate research planes with no coverage
in the research queue (133 topics) nor in the 2649 SKILL.md docs."""
import json, os, re, sys, glob

ROOT = os.path.expanduser("~")
QUEUE = os.path.join(ROOT, ".hermes/self-improvement/research_queue.json")
SKILL_DIRS = [os.path.join(ROOT, "dotfiles/skills"), os.path.join(ROOT, ".hermes/skills")]

# candidate planes: (id, label, [keywords - ANY hit counts as covered])
PLANES = [
    ("constrained_output", "受约束解码/结构化输出保证 (JSON schema adherence, grammar-constrained decoding, structured output guarantee)",
     ["constrained decoding", "grammar-constrained", "json schema adherence", "structured output guarantee",
      "schema adherence", "outlined decoding", "xgrammar", "llguidance", "jsonformer"]),
    ("semantic_cache", "语义缓存层 (semantic cache / embedding-based response reuse / cache hit routing)",
     ["semantic cache", "semantic caching", "embedding cache", "cache hit routing", "gptcache", "prompt cache semantic"]),
    ("cancel_semantics", "取消与中断语义 (cancellation / abort / interrupt propagation across agent steps)",
     ["cancellation", "cancellable", "abort signal", "interrupt propagation", "cooperative cancellation", "abortcontroller"]),
    ("multi_tenant_isolation", "多租户隔离与数据分区 (tenant isolation / row-level security / per-tenant blast radius)",
     ["tenant isolation", "row-level security", "per-tenant blast radius", "tenant partitioning", "shard isolation",
      "tenant-scoped", "cross-tenant leak"]),
    ("prompt_versioning", "提示词版本管理与回滚 (prompt registry / versioning / canary rollout of prompts)",
     ["prompt version", "prompt registry", "prompt versioning", "prompt rollback", "prompt canary", "prompt diff",
      "semantic versioning of prompt"]),
    ("agent_identity", "agent身份与委托链身份 (agent identity / attestation / delegation chain identity)",
     ["agent identity", "workload identity", "attestation", "delegation chain identity", "spiffe", "agent credential"]),
    ("context_rot", "上下文腐蚀/事实漂移检测 (context rot / fact drift / hallucination drift detection in long sessions)",
     ["context rot", "context corruption", "fact drift", "drift detection", "hallucination drift", "belief revision",
      "belief update", "contradiction detection"]),
    ("tool_lifecycle", "工具生命周期管理 (tool deprecation / schema versioning of tools / tool retirement)",
     ["tool deprecation", "tool retirement", "tool versioning", "schema versioning of tool", "tool sunset",
      "capability negotiation", "tool negotiation"]),
    ("rate_limit_backpressure", "限流与背压 (rate limiting / backpressure / adaptive concurrency for agent tool calls)",
     ["backpressure", "adaptive concurrency", "token bucket", "leaky bucket", "concurrency limit", "semaphore",
      "workload shedding", "admission control"]),
    ("human_handoff", "人机交接协议 (human handoff / escalation protocol / agent-to-human handoff with context)",
     ["human handoff", "escalation protocol", "agent-to-human", "hand-off to human", "handoff packet", "transfer to operator",
      "human-in-the-loop handoff", "on-call escalation"]),
    ("data_lineage", "数据血缘与证据溯源 (data lineage / provenance tracking / evidence chain for agent outputs)",
     ["data lineage", "evidence chain", "lineage tracking", "citation chain", "attribution chain", "provenance graph"]),
    ("eval_cost", "评估成本与采样预算 (evaluation sampling budget / LLM-as-judge cost control)",
     ["judge cost", "evaluation budget", "sampling budget", "eval budget", "grading cost", "judge token cost"]),
    ("output_validation", "输出验证/自检 (self-verification / self-consistency check / verifier model)",
     ["self-verification", "self-verification loop", "verifier model", "self-consistency check", "reflective verification",
      "self-check", "confidence calibration"]),
    ("batch_pipeline", "批处理与异步管线 (batch processing / async pipeline / queue-based agent workflows)",
     ["batch processing", "async pipeline", "pipeline parallelism", "backfill", "streaming pipeline", "dataflow"]),
    ("multimodal_agent", "多模态agent (vision/LLM agent / screen understanding / document agent)",
     ["vision agent", "screen understanding", "document agent", "visual agent", "ocr agent", "multimodal agent",
      "screenshot understanding"]),
    ("agent_identity_registry", "agent注册表与发现 (agent registry / agent discovery / agent card marketplace)",
     ["agent registry", "agent discovery", "agentcard", "agent card", "agent directory", "agent catalog",
      "agent marketplace"]),
]

def load_queue_text():
    with open(QUEUE, encoding="utf-8", errors="replace") as f:
        raw = f.read()
    try:
        d = json.loads(raw, strict=False)
    except Exception:
        return raw
    parts = []
    for k in ("topics", "new_entries"):
        for t in d.get(k, []) or []:
            parts.append(t.get("topic", ""))
            parts.extend(t.get("new_findings", []) or [])
            parts.extend(t.get("new_knowledge", "") and [t["new_knowledge"]] or [])
            parts.extend(t.get("result", "") and [t["result"]] or [])
    parts.append(d.get("note", ""))
    return "\n".join(parts)

def load_skills_text():
    texts = []
    files = []
    for sd in SKILL_DIRS:
        for p in glob.glob(os.path.join(sd, "**", "SKILL.md"), recursive=True):
            files.append(p)
    for p in files:
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                texts.append(f.read().lower())
        except Exception:
            pass
    return "\n".join(texts), len(files)

qtext = load_queue_text().lower()
stext, nfiles = load_skills_text()

print(f"# queue chars={len(qtext)}  skill files={nfiles}  skill chars={len(stext)}")
print()
rows = []
for pid, label, kws in PLANES:
    qh = sum(1 for k in kws if k in qtext)
    sh = sum(1 for k in kws if k in stext)
    rows.append((sh, qh, pid, label, kws))

rows.sort()
for sh, qh, pid, label, kws in rows:
    tag = "ZERO" if (sh == 0 and qh == 0) else ("skill-only" if sh == 0 else "covered")
    print(f"[{tag:10}] skill_hits={sh} queue_hits={qh}  {pid}")
    print(f"             {label}")
    for k in kws:
        print(f"               - {k!r}: q={k in qtext} s={k in stext}")
    print()
