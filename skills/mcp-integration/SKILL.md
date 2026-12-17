---
name: mcp-integration
description: MCP (Model Context Protocol) 2026 status, 2,500+ servers, ecosystem registry, and Hermes integration patterns. Use when wiring external tools into Hermes via MCP stdio/HTTP transports.
---

# MCP Integration for Hermes (2026)

## Protocol Status (Nov 2025 spec, current 2026)
- **Spec**: 2025-11-25, donated to **Linux Foundation** Dec 2025. JSON-RPC 2.0 over two transports.
- **Adoption**: 2,500+ community servers, 100M+ SDK downloads. First-class in Claude, Cursor, VS Code, Kiro, Hermes, OpenClaw, Cline, Gemma 4, DeepSeek V4.
- **Transports**: `stdio` (local subprocess — max security, default) and **Streamable HTTP** (remote, replaces deprecated SSE).
  - ⚠️ **2026-07-28 spec revision**: Streamable HTTP改为纯stateless，移除了protocol-level sessions。
- **Primitives exposed by a server**: `tools` (callable functions), `resources` (read-only context: files/schemas/configs), `prompts` (reusable templates).

## MCP Registry Landscape (2026-09)
| Registry | Servers | Type | Best For |
|----------|--------|------|----------|
| [Smithery](https://smithery.ai/) | 7,000+ | Marketplace (SaaS + local CLI) | Fast prototyping |
| [MCP Market](https://mcpmarket.com/) | 10,000+ | Community directory | Browsing |
| [MCP.so](https://mcp.so/) | 19,000+ | Resource hub | Research |
| [Official Registry](https://registry.modelcontextprotocol.io) | Metadata only | Metaregistry | Upstream source |
| [TrueFoundry](https://www.truefoundry.com/) | Enterprise | VPC-native gateway | Production governance |
| [Glama](https://glama.ai/) | Metadata only | Metaregistry | Managed hosting |

⚠️ **Smithery 安全漏洞 (GitGuardian Aug 2026)**: Path traversal in Docker build config → Docker credentials exfil → 3,000+ hosted服务器被入侵，fly.io tokens泄露。**避免使用Smithery SaaS托管生产服务**。改用官方 `@modelcontextprotocol/*` npm包直接npx运行。

## 5 Key MCP Servers (updated 2026-09)
1. **`@modelcontextprotocol/server-filesystem`** — sandboxed FS read/write. Path arg = hard access boundary.
2. **`@modelcontextprotocol/server-github`** — issues, PRs, repo search. Use `tools.include` to block writes.
3. **`@brave/brave-search-mcp-server`** (官方) — ✅ Brave Search已迁移，2,000次/月免费，env `BRAVE_API_KEY`。原`@anthropic/mcp-server-brave-search`已废弃。
4. **`mcp-server-sqlite`** (uvx) — local DB read via `read_query` / `list_tables`.
5. **`chrome-devtools-mcp`** — browser automation via CDP. Pitfall: `--autoConnect` times out with many background tabs — close them first.
6. **`@modelcontextprotocol/server-memory`** — 图结构本地优先记忆层，官方维护（v2026.7.4）。
   - 工具：`create_entities/create_relations/add_observations`（写）；`search_nodes/open_nodes/read_graph`（读）；`delete_*`（删）
   - 存储：`memory.jsonl`（默认），可自定义 `MEMORY_FILE_PATH`
   - MCP Resource：`memory://knowledge-graph`（JSON格式，订阅后实时推送变更）
   - ⚠️ 数据明文本地存储，跨机器不同步，敏感数据禁用

## 高价值新增服务器 (2026)
| 服务器 | 用途 | 备注 |
|--------|------|------|
| kubernetes (Flux159/mcp-server-kubernetes) | K8s集群管理 | pod/deploy/svc操作 |
| firecrawl | 网页抓取转markdown | 比fetch更强 |
| figma | Figma设计文件读取 | |
| postgres (官方) | 数据库读写 | 默认只读 |
| fetch | 通用HTTP请求 | |
| aws-mcp | AWS Bedrock知识检索 | |

## Hermes Integration
- Config: `~/.hermes/config.yaml` → `mcp_servers:` block. Install: `uv pip install -e ".[mcp]"` (already bundled with `[all]`).
- Each server entry: `command`, `args`, `env`, `timeout` (default 120s), `connect_timeout` (60s), optional `tools.include` allowlist.
- Runntime: `hermes chat` discovers tools at startup; `/reload-mcp` after config edits; `tools` filter must be reloaded per gateway session (Telegram/Discord).

### Probing a server's tools directly (read-only)

To inspect what a server actually exposes — its tools and their MCP annotations —
without going through the agent loop, use the MCP SDK directly. **Never call a
tool while auditing; only `tools/list`.**

```python
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

async with streamable_http_client(url) as streams:
    read, write = streams[0], streams[1]          # mcp 2.x: 2-tuple
    async with ClientSession(read, write) as session:
        await session.initialize()
        result = await session.list_tools()
```

**`mcp` SDK version trap (verified on mcp 2.3.0):** `streamable_http_client`
yields a **2-tuple** `TransportStreams`; the 1.x `streamablehttp_client` yielded a
3-tuple `(read, write, get_session_id)`. Unpacking 3 values against 2.x raises
`ValueError: not enough values to unpack`, which surfaces as an opaque
`ExceptionGroup: unhandled errors in a TaskGroup` because the failure happens
inside the transport's task group. Hermes itself does
`async with streamable_http_client(url) as streams:` then indexes `streams[0]`
and `streams[1]` — follow that shape. Also note the name changed
(`streamablehttp_client` → `streamable_http_client`).

Ready-made auditor for this machine:
`skills/research/agent-tool-effect-semantics-2026/scripts/effect_semantics_audit.py`
(classifies every discovered tool by effect tier and reports which of the eight
external-effect anomalies the MCP interface can exclude).

### Which MCP annotations Hermes actually consumes

Only **one** of the four `ToolAnnotations` hints is enforced on the call path:

| Hint | Consumed at call time? |
|---|---|
| `readOnlyHint` | **Yes** — `tools/mcp/handlers.py` (`_annotation_read_only_hint`) → `tools/mcp/policy.py`; gates calls to `trust: untrusted` servers |
| `destructiveHint` | No — only extracted (`tools/mcp/schema.py`) and shown in the CLI picker |
| `idempotentHint` | No — extracted only |
| `openWorldHint` | No — extracted only |

So the annotations are *descriptive metadata*, not an enforcement mechanism. Do
not treat `idempotentHint: true` as permission to retry a side-effecting call
(an absent hint is not a guarantee either, and the spec requires clients to
treat annotations from untrusted servers as untrusted).

## Security Checklist (must-pass before production)
- [ ] `tools.include` allowlist — never expose full server surface to the agent
- [ ] Secrets in `.env` / profile env, **never** in prompts or committed config
- [ ] FS server: path arg is the trust boundary — keep it narrow
- [ ] Audit tool names for `delete` / `execute` / `publish` / `transfer` / `send`
- [ ] Stale gateway processes = missing tools after config change — restart, don't just edit
- [ ] WSL: start Hermes from `/home/...` not `/mnt/c/Users/...` when bridging to Windows stdio

## Use MCP vs Native vs Direct API
- **MCP**: existing server, multi-agent shared bridge, broad ecosystem tool
- **Native Hermes tool**: first-class integration already exists (web_search, terminal, browser, etc.)
- **Direct API**: tight auth/scope control, predictable schema, single-narrow integration