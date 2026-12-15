English | [简体中文](README.zh-CN.md)

# Loom Agent

**A local-first Coding Agent runtime built for transparency, safety, and control.**

Give Loom a goal and it plans, inspects your codebase, invokes tools, edits files, runs commands in isolation, verifies evidence, and returns an **evidence-backed** answer.

- Handcrafted agent loop paired with an optional compiled **LangGraph** state graph (default)
- **25 structured event types** across the full execution lifecycle for real-time streaming, replay, and auditing
- **Unified Thinking & Multimodal Vision** + **Runtime Model Switching**: connect any OpenAI-compatible provider or local gateway, switch models & vision capability live in memory without touching `.env`
- **Offline-first verification**: comprehensive deterministic self-check suites without spending API tokens

---

## Key Capabilities

### Execution & Performance

| Feature | Description |
|---|---|
| **Dual Orchestrator** | **Graph** engine (compiled LangGraph, default) and **Legacy** loop share `AgentCore._pre_turn_check` with identical event/state contracts |
| **Fast-Path & On-Demand Reflect** | `LOOM_FAST_PATH=1` resolves lightweight conversational queries in a **single model call** (skipping full tree scans, RAG, planning, and audit footers); `LOOM_REFLECT_MODE=auto` triggers reflection only on consecutive errors, tight remaining budget, or every *N* turns |
| **Plan → Act → Reflect** | Structured step planning, tool execution, and adaptive re-planning on blockers |
| **Intent & Evidence Gates** | Classifies intent (`chat`, `diagnostic`, `repair`, `implementation`, `test_authoring`) and enforces `audit_gate` verification checks before marking work `done` |
| **4-D Budgets & Anti-Looping** | Bounds turns, wall-clock seconds, tool calls, and identical call repeats, with single-shot bounded extensions on active progress plus zero-progress circuit breakers |

### Unified Thinking & Multimodal Vision + Runtime Model Settings

| Feature | Description |
|---|---|
| **In-Memory Model Settings UI** | Switch providers (**Magpie local gateway**, Bailian/Qwen, DeepSeek, Xfyun MaaS, or any custom OpenAI-compatible endpoint), Base URL, API Key, model name, and **`main_vision`** live via `GET/PUT /api/settings/llm` — takes effect on the **next task** without storing keys on disk or echoing secrets |
| **Unified Vision Pipeline (`main_vision`)** | When enabled, screenshots from `capture_screen` and local images from `view_image` flow directly into the main model context via path-based `ImageRef`; `desktop_locate` automatically reuses the active main model |
| **Standalone VLM Override** | Still supports explicit `LOOM_VISION_MODEL` + `LOOM_VISION_API_KEY` (or `BAILIAN_API_KEY`) override when pairing a text-only reasoning model with a separate vision model; includes `dev/probe_vision_input.py` to test multimodal compatibility on any endpoint |
| **Streaming Resilience** | Requests `stream_options.include_usage` by default with automatic memory-cached 400 fallback for unsupported endpoints, stream-open retries, and ordered candidate rotation (`LOOM_MODELS`) |

### Permissions & Security Boundaries

Four session modes enforced **server-side by filtering the tool registry**, not prompt instructions alone:

| Mode | Scope |
|---|---|
| `read-only` | Read-only registry (`write`, `exec`, and desktop-control mutation tools are absent; `view_image`, `capture_screen`, `search_docs`, etc. remain available) |
| `workspace-write` | Read/write inside the workspace and sandboxed commands; desktop tools stripped |
| `full-access` | Lifts workspace write restrictions |
| `desktop` | Enables full desktop automation (`capture_screen`, UIA tree tools via MCP, `desktop_locate`, click/type) with dedicated desktop budgets |

Additional safeguards:

- **Subtask Isolation**: `spawn_subtask` / `spawn_parallel` inherit the parent's `session_mode`, `forbidden_paths`, intersected `allowed_paths` (cannot widen parent scope), runtime model adapter, and live `main_vision` setting
- **Sandboxed Execution & Path Safety**: `run_command` executes exclusively inside Docker; paths are checked with `os.path.realpath` against traversal and symlink escapes; automatic pre-edit/pre-delete backups; optional Windows ACL restricted tokens (`LOOM_ACL_MODE`)
- **Hardened Local HTTP Boundary**: strict anchored origin regex (`localhost` / `127.0.0.1` / `tauri.localhost`) on CORS plus optional `LOOM_API_TOKEN` Bearer auth (automatically generated via OS CSPRNG and injected by the Tauri 2 launcher)

### Tools

| Category | Tools |
|---|---|
| Files & Images | `read_file`, `list_files`, `write_file`, `edit_file` (line & hash anchored), `delete_file` (auto-backup), `view_image` (read-only workspace image loader) |
| Execution | `run_command` (Docker sandbox), `terminal` (host shell, gated by mode) |
| Desktop & Vision | `capture_screen`, `desktop_locate` (scale-aware coordinate locator reusing unified or override VLM), `vision_look`, `desktop_click`, `desktop_type` (via MCP) |
| Search & History | `search_docs` (SQLite FTS5 BM25 + optional local ONNX vector hybrid RRF), `web_search` (per-task toggle), `session_history` |
| Collaboration & Skills | `ask_user`, `spawn_subtask`, `spawn_parallel`, `load_skill` (3-stage progressive disclosure) |
| MCP | Official MCP SDK persistent client (tested with `agent-desktop`, SolidWorks MCP, etc.) |

### Context & Persistence

- **KV Prompt Cache Friendly Layout**: strict stable-to-volatile ordering (`system → goal → knowledge → append-only history → dynamic (plan + progress) → phase_hint`) without sliding-window prefix mutations between turns
- **Token & Context Hygiene**: disk spill storage, head/tail pruning for oversized tool outputs, hash-based file read reuse, and `ImageRef` lazy image loading/offloading (keeps most recent images, replaces older ones with disk path placeholders)
- **3-Tier Persistence & Branching**: separate SQLite storage for message history, `TaskState` snapshots, and event logs; incremental session projections; worker-thread file auditing; **session branching** from safe turn boundaries (with abandoned-path summaries and SVG branch tree visualization); checkpoint crash recovery

### UI & Desktop App

- **Web UI**: Chat + Execution Flow views, live token counter, runtime Model Settings dialog, workspace-grouped sessions & branch tree, and $O(1)$ incremental SSE event merging
- **Previews & Analytics**: sandboxed on-demand `html` / `svg` preview iframes, interactive parent-child task tree, and telemetry stats (success rate, tokens, LLM vs. tool wall clock, TTFT, multi-day trends)
- **Desktop Shell**: Tauri 2 wrapper with native folder picker, backend reuse, and automatic local API token injection

---

## Quick Start

### Prerequisites

- Python 3.11+
- Node.js 18+
- *(Optional)* Docker Desktop (required for `run_command`)

### Installation

```bash
git clone https://github.com/Lucas-1u/loom-agent.git
cd loom-agent

python -m venv .venv
./.venv/Scripts/activate        # Windows PowerShell / CMD
# source .venv/bin/activate     # macOS / Linux
pip install -r requirements.txt

cd frontend && npm install && cd ..
```

### Configuration

Copy `.env.example` to `.env` and configure any OpenAI-compatible provider or local gateway (or launch directly and configure everything in the UI's top-right **Model Settings** dialog):

```ini
LOOM_DEFAULT_MODEL=magpie        # magpie | bailian | deepseek | xfyun | custom
LOOM_MODEL=auto/deepseek-v4.1-flash
LOOM_MAIN_VISION=1               # 1 for multimodal main models, 0 for text-only
```

> **Demo-ready**: without an API key, the frontend gracefully runs in Demo Mode with built-in sample data.

### Running Locally

```bash
# 1. Start backend (default: http://127.0.0.1:8765)
python -m backend.server

# 2. Start frontend dev server (default: http://localhost:5173)
cd frontend && npm run dev
```

Open `http://localhost:5173`, pick a workspace, and submit a task.

### Vision Probe & Offline Verification

```bash
# Probe whether your active .env model endpoint accepts image_url multimodal input
./.venv/Scripts/python.exe -u dev/probe_vision_input.py

# Offline backend verification suites (no API key or network needed)
./.venv/Scripts/python.exe -u -m backend.selfcheck_agent
./.venv/Scripts/python.exe -u -m backend.selfcheck_server
./.venv/Scripts/python.exe -u -m backend.selfcheck_p1
./.venv/Scripts/python.exe -u -m backend.selfcheck_p2
./.venv/Scripts/python.exe -u -m backend.selfcheck_rag
./.venv/Scripts/python.exe -u -m backend.selfcheck_cli
./.venv/Scripts/python.exe -u -m backend.selfcheck_spawn_parallel

# Frontend tests, typecheck, bundle & lint
cd frontend
npm run test:session
npm run test:events
npm run build
npm run lint
```

---

## Architecture

```text
frontend/                    React + Vite + Tailwind; custom SSE parser, O(1) event reducer & branch tree
src-tauri/                   Tauri 2 desktop shell (OS CSPRNG token injection & backend lifecycle)
backend/
  config.py                  Centralized settings, single-source MODEL_PRESETS, version/phase metadata
  events.py                  25 event types (zero internal dependencies)
  server/
    app.py                   FastAPI routes, anchored CORS & optional Bearer auth middleware
    llm_settings.py          In-memory runtime model settings, adapter cache & unified vision resolver
    scheduler.py             Concurrency scheduler, per-task mode/vision registry filtering & branching
    runtime.py               Single-task lifecycle & ordered persistence
    store.py                 SQLite 3-tier persistence & incremental session projections
  agent/                     Agent core (AST-guarded: never imports server/)
    core.py                  Main loop & shared policy/checkpoint hooks
    graph_engine.py          Default compiled LangGraph orchestrator
    context.py               KV-cache-friendly ContextBuilder, TurnBuilder & ImageRef offloading
    audit_gate.py            Worker-thread change auditing & verification/risk gates
    read_cache.py            Read index & same-hash read reuse
    rag_coordinator.py       Prefetch, plan-time retrieval & citation tracking
    compaction.py            Spill & checkpoint compaction
    subtask.py               Subtask spawner with scope/mode/model/vision isolation
    checkpoint/              Snapshot storage & gap-checked resume validator
  tools/                     Leaf tool layer (zero dependencies on agent/ or server/)
    readonly/                read_file, list_files, capture_screen, view_image, search_docs, web_search
    mutating/                write_file, edit_file, delete_file, spawn_subtask, spawn_parallel
    computer/                desktop_locate (reuses main or override VLM), desktop_click_at
    registry.py              Tool registry, readonly_view() & without() filtering
  models/                    OpenAI-compatible adapter, streaming fallback & VisionConfig client
  history/ & rag/ & mcp/     Read-only replay/stats, FTS5+ONNX hybrid RAG, persistent MCP client
dev/                         Endpoint probe scripts (e.g., probe_vision_input.py)
```

**Strict one-way dependency invariant**: `server → agent → tools`. `TaskState` is the single source of truth; `ContextBuilder` derives model messages unidirectionally from state and turn history.

---

## License

[MIT](LICENSE)
