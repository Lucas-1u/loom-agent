[English](README.md) | 简体中文

# Loom Agent

**一个跑在自己电脑上的 Coding Agent 运行时。**

给它一句话，它会自己规划、查项目、调工具、改文件、跑命令、验证结果，最后给一份**带证据**的答案。

- 手写 Agent 循环 + 可选 LangGraph 状态图，不绑定重型框架
- 25 种结构化事件贯穿全程，每一步都可回放、可审计
- **思考与多模态统一** + **运行时模型配置**：支持任意 OpenAI 兼容端点与本地网关，图片直通主对话或按需独立覆盖
- 离线优先：无 API Key 可跑演示模式，完整离线自检不烧 Token

---

## 核心能力

### 执行与性能

| 能力 | 说明 |
|---|---|
| **双引擎** | 默认 **Graph**（LangGraph 编译状态图），**Legacy** 手写循环保留为显式兜底；双引擎共用 `AgentCore._pre_turn_check`，切换引擎不改上层契约 |
| **Fast-Path & 按需反思** | `LOOM_FAST_PATH=1` 让轻量问候/纯对话 **1 轮直答**（跳过全盘扫描、自动 RAG、Plan 与固定末段）；`LOOM_REFLECT_MODE=auto` 仅在连续出错、余量紧张或达到固定间隔时触发反思 |
| **持久清单（`update_todo`）** | 默认流程收敛到 **`update_todo`**（跨压缩保留任务清单与已验证进展锚点）；前置 `PLAN` 阶段改为可选（`--plan` / `use_plan_phase=True`） |
| **意图识别与两段式收尾** | 区分 `chat` / `diagnostic` / `repair` / `implementation` / `test_authoring`，准确剥离局部保护句避免误判只读；执行「**解决优先 + 诚实兜底**」两段式收尾纪律 |
| **风险与证据门禁** | 动作前走 Policy 风险评估，结束前走 `audit_gate` 核验改动范围、实测证据与计划真实状态，禁止“声称完成但未验证” |
| **自适应预算与反循环** | 轮次 / 秒数 / 工具调用数 / 同调用重复次数限制；健康推进时支持多轴联动预续期（`budget_policy.py`），配合零进展检测、软熔断与硬熔断 |

### 思考与多模态统一 & 运行时模型配置

| 能力 | 说明 |
|---|---|
| **进程内模型切换与偏好持久化** | 界面右上角「模型配置」面板（`GET/PUT /api/settings/llm`、`POST /api/settings/llm/reset`）支持实时切换供应商（Magpie 本地网关 / 阿里百炼 / DeepSeek / 讯飞 MaaS / 自定义 OpenAI 兼容）、Base URL、API Key、上下文长度与模型名，**对下一个任务生效**；Key 仅存内存**不落盘、不回显**，非敏感偏好（如 `context_window`）持久化到 `sandbox/llm_prefs.json`；本地网关自动探测 `/v1/models` 实时发现新模型并提供快捷点选标签 |
| **统一视觉通道（`main_vision`）** | 开启「主模型支持视觉输入」后，`capture_screen` 截图与 `view_image` 读图结果直接作为引用 `ImageRef` 送入主模型；`desktop_locate` 自动复用当前主模型，不再强制维护两套模型与 Key |
| **独立覆盖向后兼容** | 仍可通过 `LOOM_VISION_MODEL` + `LOOM_VISION_API_KEY`（或 `BAILIAN_API_KEY`）显式挂载独立视觉模型；附带 `dev/probe_vision_input.py` 一键实测任意端点是否支持 `image_url` |
| **流式韧性与候选轮换** | 流式默认注入 `stream_options.include_usage` 获取真实用量（不支持端点自动记忆降级），支持建流 429/网络重试、参数剥离重试与 `LOOM_MODELS` 有序候选轮换 |

### 权限与安全边界

四种会话权限模式，**服务端按模式切换工具注册表**，不靠提示词口头约束：

| 模式 | 能力范围 |
|---|---|
| `read-only` | 只读视图：写、执行、桌面写入类工具根本不注册（`view_image`、`capture_screen`、`search_docs` 等只读能力可用） |
| `workspace-write` | 可读写工作区内文件、运行沙箱命令；剔除桌面操控工具 |
| `full-access` | 解除工作区路径写限制 |
| `desktop` | 开放完整桌面操控（截屏、元素快照、视觉坐标定位、点击与输入）及桌面专属长任务预算 |

配套安全措施：

- **父子任务防逃逸**：`spawn_subtask` / `spawn_parallel` 强制继承父任务权限模式与 `forbidden_paths`，`allowed_paths` 仅允许收紧、不可放宽，并同步最新运行时模型与 `main_vision` 状态
- **命令与文件沙箱**：`run_command` 仅通过 Docker 容器执行；路径校验基于 `realpath` 防 `../` 与符号链接逃逸；修改/删除前自动备份；支持可选 **Windows ACL 受限令牌**（`LOOM_ACL_MODE`）与 `ChangeRecord` 审计追踪
- **本地 HTTP 安全边界**：CORS 正则严格锚定本机源（`localhost` / `127.0.0.1` / `tauri.localhost`），支持 `LOOM_API_TOKEN` Bearer 鉴权；Tauri 2 桌面端启动时由 OS CSPRNG 生成一次性随机令牌并注入前后端通信

### 工具箱

| 分类 | 工具 |
|---|---|
| 文件与看图 | `read_file`、`list_files`、`write_file`、`edit_file`（行号/内容 hash 锚定）、`delete_file`（删前备份）、`view_image`（只读查看工作区内图片） |
| 命令执行 | `run_command`（Docker 沙箱）、`terminal`（宿主机 shell，随会话模式开放） |
| 桌面与视觉 | `capture_screen`、`desktop_locate`（统一主模型或独立 VLM 坐标定位 + 缩放反算）、`vision_look`（独立视觉模型/纯文本模式辅助问答）、`desktop_click`、`desktop_type`（经 MCP） |
| 检索与历史 | `glob_files`（递归通配查找）、`grep_search`（带范围与上下文的字面量/正则行搜索）、`search_docs`（按需 SQLite FTS5 BM25 + 可选本地 ONNX 向量 RRF 混合检索，支持懒建索引与 `path_prefix` / `exclude`）、`web_search`（按任务显式开启）、`session_history`；本地检索共用 `.loomignore` |
| 协作与技能 | `update_todo`（持久清单与笔记）、`ask_user`、`spawn_subtask`、`spawn_parallel`、`load_skill`（三级渐进披露 + 输入框 `/` 补全） |
| 外部扩展 | MCP 官方 SDK 常驻 Client，支持 **`gateway_guards`**（在 `read-only` 模式下按内部 `effect` 放行查询、拦截写入；已验证 `agent-desktop`、SolidWorks MCP 等） |

### 上下文与持久化

- **KV Prompt Cache 友好排版**：严格按 `system → goal → knowledge → history(append-only) → (plan + progress) → phase_hint` 从稳到变排列，关闭每轮静默滑动篡改前缀，配合固定检查点压缩保证多轮前缀缓存命中
- **Agentic Search 优先**：`LOOM_RAG_AUTO` 默认 **`0`**（关闭第 0 轮静默跨目录硬注入），模型按路由规则主动选择 `read_file` / `glob_files` / `grep_search` / `search_docs`，并支持 `path_prefix` / `exclude` 与 `.loomignore`
- **上下文减负**：Spill 磁盘溢出存储、长工具结果头尾修剪、同文件同 hash 读取复用、`ImageRef` 引用式图像卸载（默认保留最近 **24** 张，旧图转路径占位符）
- **三层持久化与分支**：消息历史 / 任务快照 / 事件流独立落盘；事件投影表支持全量/单任务重建与增量维护；异步工作线程文件扫描；支持从安全轮次边界**派生分支任务**（含放弃路径摘要与 SVG 分支连线图）与 Checkpoint 断点自动/手动恢复

### 界面与桌面壳

- **主界面**：聊天视图 + 执行流视图、顶部实时 Token 计数与模型配置弹窗（含模型快捷标签）、输入框 `/` 技能补全、工作区会话分组与分支树、$O(1)$ 增量事件合并不卡顿
- **沙箱预览与诊断**：Markdown 内 `html` / `svg` 代码块按需沙箱 iframe 渲染；任务树可视化；统计页（成功率、Token、LLM/工具墙钟拆解、TTFT、趋势图）
- **桌面端**：Tauri 2 桌面应用，支持复用已有后端、原生目录选择与自动注入本机鉴权令牌

---

## 快速开始

### 环境要求

- Python 3.11+
- Node.js 18+
- （可选）Docker Desktop（启用 `run_command` 容器沙箱）

### 安装依赖

```bash
git clone https://github.com/Lucas-1u/loom-agent.git
cd loom-agent

python -m venv .venv
./.venv/Scripts/activate        # Windows PowerShell / CMD
# source .venv/bin/activate     # macOS / Linux
pip install -r requirements.txt

cd frontend && npm install && cd ..
```

### 配置 `.env`

复制 `.env.example` 为 `.env`，填入任意 OpenAI 兼容端点或预设供应商配置（也可以不改 `.env`，直接启动后在界面右上角「模型配置」弹窗里临时配置）：

```ini
LOOM_DEFAULT_MODEL=magpie        # 可选: magpie | bailian | deepseek | xfyun | custom
LOOM_MODEL=auto/deepseek-v4.1-flash
LOOM_MAIN_VISION=1               # 主模型支持看图时设为 1；纯文本模型设为 0
```

> 无 Key 也能启动：未配置有效凭证时前端仍可进入界面并用演示数据体验交互。

### 启动运行

```bash
# 1. 启动后端（默认 http://127.0.0.1:8765）
python -m backend.server

# 2. 启动前端（默认 http://localhost:5173）
cd frontend && npm run dev
```

打开 `http://localhost:5173`，新建会话并选择工作区即可开始任务。

### 视觉探针与离线自检

```bash
# 探测当前 .env 配置的模型端点是否支持 image_url 多模态输入
./.venv/Scripts/python.exe -u dev/probe_vision_input.py

# 后端全离线自检套件（无需 API Key / 网络）
./.venv/Scripts/python.exe -u -m backend.selfcheck_agent
./.venv/Scripts/python.exe -u -m backend.selfcheck_server
./.venv/Scripts/python.exe -u -m backend.selfcheck_p1
./.venv/Scripts/python.exe -u -m backend.selfcheck_p2
./.venv/Scripts/python.exe -u -m backend.selfcheck_rag
./.venv/Scripts/python.exe -u -m backend.selfcheck_mcp
./.venv/Scripts/python.exe -u -m backend.selfcheck_workflow
./.venv/Scripts/python.exe -u -m backend.selfcheck_cli
./.venv/Scripts/python.exe -u -m backend.selfcheck_spawn_parallel

# 前端校验与单测
cd frontend
npm run test:session
npm run test:events
npm run test:slash
npm run build
npm run lint

# Tauri 2 桌面端 release 打包（内嵌 frontend/dist）
cd ../src-tauri
cargo build --release --features custom-protocol
```

---

## 仓库架构

```text
frontend/                    React + Vite + Tailwind；自研 SSE 解析、$O(1)$ 事件状态管理与分支树
src-tauri/                   Tauri 2 桌面壳（OS CSPRNG 令牌生成、后端拉起与生命周期管理）
backend/
  config.py                  集中配置、MODEL_PRESETS 唯一预设源、版本元信息
  events.py                  25 种事件契约（无外部模块反向依赖）
  server/
    app.py                   FastAPI 路由、CORS 锚定与可选 Bearer 鉴权中间件
    llm_settings.py          进程内运行时模型配置、多适配器缓存与统一视觉配置解析
    scheduler.py             并发槽位调度、按模式/视觉过滤工具注册表、分支派生
    runtime.py               单任务生命周期管理与有序状态落盘
    store.py                 SQLite 三层持久化与会话投影增量维护
  agent/                     Agent 内核（AST 守卫禁止 import server/）
    core.py                  Agent 主循环与策略入口
    graph_engine.py          默认 LangGraph 状态图引擎
    context.py               KV Cache 友好上下文构建、TurnBuilder、ImageRef 卸载
    audit_gate.py            异步文件改动审计与证据/风险闭环门禁
    read_cache.py            已读索引与相同 hash 读取复用
    rag_coordinator.py       预检索、按需检索与引用溯源
    compaction.py            溢出与固定检查点上下文压缩
    budget_policy.py         自适应多轴预算预续期与熔断
    subtask.py               父子任务派生与权限/模型隔离
    checkpoint/              断点快照与安全恢复判定
  tools/                     工具层（不依赖 agent/ 与 server/）
    readonly/                read_file、list_files、glob_files、grep_search、update_todo、capture_screen、view_image、search_docs、web_search 等
    mutating/                write_file、edit_file、delete_file、spawn_subtask、spawn_parallel
    computer/                desktop_locate（动态复用主模型或独立 VLM）、desktop_click_at
    registry.py              工具注册、readonly_view 与 without() 多工具裁剪
  models/                    OpenAI 兼容适配器、流式 fallback 与 VisionConfig 视觉客户端
  history/ & rag/ & mcp/     只读历史回放/统计、FTS5+ONNX 混合检索、MCP 常驻网关
dev/                         在线探针脚本（probe_vision_input.py 等）
```

**单向依赖守卫**：`server → agent → tools`，`TaskState` 为唯一状态真相，`ContextBuilder` 从状态与消息历史单向派生上下文。

---

## 许可

[MIT](LICENSE)
