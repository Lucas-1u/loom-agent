"""
Loom Agent v0.1 · 配置

集中所有可调参数。优先级：环境变量 > .env 文件 > 这里的默认值。

★ 为什么不用 pydantic-settings 的 BaseSettings 自动读环境变量？
  可用，但会让「配置从哪来」变得不透明（对学习者不友好）。
  这里显式列出每个字段 + 显式写明环境变量名，读代码时就看得见全貌。
  等配置项超过 30 个再考虑换。（可理解性 > 代码量）
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("loom.config")

# --------------------------------------------------------------------------- #
# 路径
# --------------------------------------------------------------------------- #
# backend/config.py → backend/ → loom/ → Loom_agent/
BACKEND_DIR = Path(__file__).resolve().parent
LOOM_DIR = BACKEND_DIR.parent
PROJECT_ROOT = LOOM_DIR.parent
DOCS_DIR = PROJECT_ROOT / "docs"

# 版本与开发阶段元信息（/api/health 统一读取，避免路由层硬编码漂移）
LOOM_VERSION = "0.1.0"
LOOM_PHASE = "M6+"


def load_dotenv_if_present() -> None:
    """
    加载 loom/.env（若存在）。

    为什么手写而不直接 import dotenv 就在模块顶层调用？
      → 因为要让 import 顺序可控：先 load_dotenv，再读 os.environ。
        而且 python-dotenv 缺失时也不该让整个程序崩掉（降级为只读环境变量）。
    """
    try:
        from dotenv import load_dotenv  # type: ignore

        env_file = LOOM_DIR / ".env"
        if env_file.exists():
            load_dotenv(env_file, override=False)
    except ImportError:
        pass


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


def _env_int(key: str, default: int) -> int:
    raw = _env(key)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(key: str, default: float) -> float:
    raw = _env(key)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


# --------------------------------------------------------------------------- #
# 服务端点
# --------------------------------------------------------------------------- #
@dataclass
class ServerConfig:
    """本地 HTTP 服务（P5 之后用；v0.1a CLI 阶段也会起，方便边跑边看）"""

    host: str = "127.0.0.1"   # ★ 绝不改成 0.0.0.0 —— 这是本机 Agent，不该对外暴露
    port: int = 8765
    # 可选本机访问令牌（P2 §4.3）：桌面端启动时由 Tauri 注入一次性随机值；
    # 本地开发默认留空（兼容现有 dev 模式与测试）。
    api_token: str = ""

    @classmethod
    def from_env(cls) -> "ServerConfig":
        return cls(
            host=_env("LOOM_HOST", "127.0.0.1"),
            port=_env_int("LOOM_PORT", 8765),
            api_token=_env("LOOM_API_TOKEN", ""),
        )


# --------------------------------------------------------------------------- #
# 模型
# --------------------------------------------------------------------------- #
@dataclass
class ModelConfig:
    """
    ModelAdapter 的配置。

    ★ 关键设计：一个 Adapter 实现服务两个供应商。
      百炼与 DeepSeek 都是 OpenAI 兼容接口，唯一区别是 base_url / api_key / model 名。
      所以不需要写两套代码 —— 见 models/openai_compat.py。
    """

    provider: str = "bailian"     # bailian | deepseek
    model: str = "qwen3.7-plus"
    # ★ 有序候选模型列表（第四批后的用户要求）：
    #   同一个 API Key，按顺序用；某个模型没额度/不可用就换下一个。
    #   models[0] 才是真正的主模型（model 字段与之保持一致）。
    models: list[str] = field(default_factory=list)
    base_url: str = ""
    api_key: str = ""
    temperature: float = 0.2      # Agent 任务要稳定，低温
    timeout_s: float = 35.0       # 百炼 strict JSON 实测 14.6s，留足余量
    max_retries: int = 2
    # ★ 2026-12-13：本进程启动时的默认值快照（只读）。
    #   前端可以通过 /api/settings/llm 覆盖 provider/base_url/api_key/model，
    #   覆盖存内存、不写 .env；「恢复默认」时回落到这里。
    #   runtime.py 用它实现「覆盖 → 新建 adapter」和「撤销覆盖 → 回到原值」。
    default_provider: str = ""
    default_base_url: str = ""
    default_api_key: str = ""
    default_model: str = ""
    default_models: list[str] = field(default_factory=list)

    # ---- 供应商预设 --------------------------------------------------------
    # ★ 只有一份真相：MODEL_PRESETS（文件下方，前端面板也从它读）。
    #   这里只做形状转换，不再各抄一份 —— 抄两份的下场是补了预设、
    #   from_env 却不认，静默回落成 bailian。
    PRESETS: dict[str, dict[str, str]] = field(
        default_factory=lambda: {
            pid: {
                "base_url": spec["base_url"],
                "model": spec["model"],
                "key_env": spec["key_env"],
            }
            for pid, spec in MODEL_PRESETS.items()
        },
        repr=False,
    )

    @classmethod
    def from_env(cls, provider: str = "") -> "ModelConfig":
        llm = cls()
        # ★ 只从 MODEL_PRESETS 派生，不另抄一份
        presets = {
            pid: (spec["base_url"], spec["model"], spec["key_env"])
            for pid, spec in MODEL_PRESETS.items()
        }
        prov = (provider or _env("LOOM_DEFAULT_MODEL", "bailian")).lower()
        # ★ 静默回落是陷阱：以前写错供应商名会被悄悄换成 bailian，
        #   表现为"我明明配了 magpie，怎么还在打百炼"。改成出声但继续启动 ——
        #   前端右上角的配置面板就是用来纠正这件事的。
        if prov not in presets:
            log.warning(
                "未知的模型供应商「%s」（可选：%s），已回落到 bailian；"
                "可在界面右上角「模型配置」里改正。",
                prov, " / ".join(presets),
            )
            prov = "bailian"
        base_url, model, key_env = presets[prov]
        primary = _env("LOOM_MODEL", model)
        # LOOM_MODELS：逗号/空格分隔的有序候选列表；第一个是主模型
        raw = _env("LOOM_MODELS", "")
        models = [m.strip() for m in raw.replace(",", " ").split() if m.strip()]
        if not models:
            models = [primary] if primary else []
        elif primary and primary not in models:
            models = [primary] + models
        # magpie 网关不校验 key，但 OpenAI SDK 不接受空 api_key —— 给占位值
        api_key = _env(key_env, "")
        if not api_key and prov == "magpie":
            api_key = "loom-local"
        cfg = cls(
            provider=prov,
            model=models[0] if models else primary,
            models=models,
            base_url=_env("LOOM_BASE_URL", base_url),
            api_key=api_key,
            temperature=_env_float("LOOM_TEMPERATURE", 0.2),
            timeout_s=_env_float("LOOM_TIMEOUT", 35.0),
            max_retries=_env_int("LOOM_MAX_RETRIES", 2),
        )
        # 默认值快照：前端「恢复默认」用它，不读 .env（可能已被前端覆盖）
        cfg.default_provider = cfg.provider
        cfg.default_base_url = cfg.base_url
        cfg.default_api_key = cfg.api_key
        cfg.default_model = cfg.model
        cfg.default_models = list(cfg.models)
        return cfg

    @property
    def configured(self) -> bool:
        return bool(self.api_key)


# 上下文窗口默认与边界（tokens，由用户在前端「模型配置」面板自行设定）
DEFAULT_CONTEXT_WINDOW: int = 128_000
MIN_CONTEXT_WINDOW: int = 8_000
MAX_CONTEXT_WINDOW: int = 2_000_000


@dataclass
class RuntimeModelConfig:
    """
    运行时可覆盖的模型配置（2026-12-13）。

    ★ 为什么要有它：
      以前"换模型 / 换 key / 换供应商"只能改 .env 再重启后端 —— 而 Loom 会
      被打包发给别人用，让对方去编辑 .env 是不现实的。所以：
        · 界面上填的 provider / base_url / api_key / model 存**进程内存**，
          立刻对**下一个任务**生效（正在跑的任务不受影响，它已经在用自己的 adapter）；
        · 不写回 .env、不落盘 —— 这是用户临时填的凭据，不该留在磁盘上；
        · 重启后回到 .env 的值（`ModelConfig.default_*` 快照）。

    ★ `api_key` 永不回显：`public()` 只给 `api_key_set` 布尔值。
    """

    provider: str = ""
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    # 预设里该供应商的候选模型（前端下拉的"推荐"来源，可手填覆盖）
    preset_models: list[str] = field(default_factory=list)
    # 主模型是否直接接收多模态图片（思考 + 视觉统一）
    main_vision: bool = False
    # 用户设定的模型上下文长度（tokens，达到约 80% 时自动触发上下文压缩）
    context_window: int = DEFAULT_CONTEXT_WINDOW

    @property
    def configured(self) -> bool:
        return bool(self.base_url) and bool(self.model)

    def public(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "api_key_set": bool(self.api_key),
            "preset_models": list(self.preset_models),
            "main_vision": bool(self.main_vision),
            "context_window": int(self.context_window),
        }


# --------------------------------------------------------------------------- #
# 供应商预设（前端「模型配置」面板的数据源）
# --------------------------------------------------------------------------- #
# ★ 唯一真相：预设只在这里定义一次，`ModelConfig.from_env` 也读它 ——
#   两处各抄一份的下场就是「补了预设、from_env 却不认」，静默回落。
#
# 字段：
#   label        界面显示名
#   base_url     默认网关地址（magpie 是本机回环；custom 为空 = 由用户填）
#   model        默认模型名
#   key_env      该供应商的 .env 键名（界面上填的 key 覆盖它）
#   models       推荐模型清单（前端下拉候选，可手填覆盖）
#   key_optional true = 网关不校验 key（magpie / 自建 llama.cpp / ollama 之类）
#   local        true = 指向本机回环（错误提示要说人话："先把网关开起来"）
#   tip          一句话说明，直接显示在面板里
MODEL_PRESETS: dict[str, dict[str, Any]] = {
    "magpie": {
        "label": "Magpie 本地网关",
        "base_url": "http://127.0.0.1:3425/v1",
        "model": "auto/deepseek-v4.1-flash",
        "key_env": "MAGPIE_API_KEY",
        "models": [
            "auto/deepseek-v4.1-flash",
            "auto/hy4flash-free",
            "maas/qwen4-max",
            "maas/deepseek-v4.1-flash-1214",
            "codex/gpt-6-luna",
            "codex/gpt-5.6-luna",
            # 两个 WorkBuddy 是两个独立供应商、同名的两路 DeepSeek：
            #   workbuddy/    = WorkBuddy（腾讯 CodeBuddy 中国版, codebuddy.cn/copilot.tencent.com）
            #   workbuddy-ai/ = WorkBuddy AI（国际版, workbuddy.ai/codebuddy.ai）
            "workbuddy/deepseek-v4.1-flash",      # WorkBuddy（中国版）· DeepSeek
            "workbuddy/hy4flash-free",            # WorkBuddy（中国版）· Hy4 免费
            "workbuddy-ai/deepseek-v4.1-flash",   # WorkBuddy AI（国际版）· DeepSeek
            "workbuddy-ai/hy4flash-free",         # WorkBuddy AI（国际版）· Hy4 免费
        ],
        "key_optional": True,
        "local": True,
        "main_vision": True,
        "tip": "本机 Magpie 网关（OpenAI 兼容）。模型名带「供应方/」前缀：auto=智能路由，codex=Codex，workbuddy=WorkBuddy（中国版），workbuddy-ai=WorkBuddy AI（国际版）；key 可不填。",
    },
    "bailian": {
        "label": "阿里百炼（通义千问）",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen3.7-plus",
        "key_env": "BAILIAN_API_KEY",
        "models": ["qwen3.7-plus", "qwen3.7-max", "qwen3-coder-plus"],
        "key_optional": False,
        "local": False,
        "main_vision": False,
        "tip": "DashScope OpenAI 兼容模式，需要百炼 API Key。",
    },
    "deepseek": {
        "label": "DeepSeek 官方",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "key_env": "DEEPSEEK_API_KEY",
        "models": ["deepseek-chat", "deepseek-reasoner"],
        "key_optional": False,
        "local": False,
        "main_vision": False,
        "tip": "DeepSeek 官方 API，需要 DeepSeek API Key。",
    },
    "xfyun": {
        "label": "讯飞 MaaS",
        "base_url": "https://maas-api.cn-huabei-1.xf-yun.com/v2",
        "model": "spark-x2.6",
        "key_env": "XFYUN_API_KEY",
        "models": ["spark-x2.6"],
        "key_optional": False,
        "local": False,
        "main_vision": False,
        "tip": "讯飞星火 MaaS，/v2/chat/completions 为标准 OpenAI 形状。",
    },
    "custom": {
        "label": "自定义（OpenAI 兼容）",
        "base_url": "",
        "model": "",
        "key_env": "LOOM_API_KEY",
        "models": [],
        "key_optional": False,
        "local": False,
        "main_vision": False,
        "tip": "任意 OpenAI 兼容端点：填 base_url（到 /v1 为止）、模型名与 API Key。",
    },
}


def model_preset_catalog() -> list[dict[str, Any]]:
    """给前端的供应商清单（不含任何密钥，只有键名）。"""
    return [{"id": pid, **spec} for pid, spec in MODEL_PRESETS.items()]


# --------------------------------------------------------------------------- #
# 预算（与 state.Budgets 的默认值同源）
# --------------------------------------------------------------------------- #
@dataclass
class BudgetConfig:
    max_turns: int = 20
    max_seconds: float = 300.0
    max_tool_calls: int = 40
    max_same_call_repeat: int = 3
    max_errors: int = 5
    approval_timeout_s: float = 180.0
    min_evidence: int = 1

    # ---- 桌面模式专属预算（desktop 权限模式用）------------------------
    # ★ 桌面控制是"截图→定位→点击→验证"的多轮往返，300s 天然偏紧。
    #   单独给桌面模式一套预算，不污染其他模式的默认。
    # ★ **0 = 不设上限**（2026-11-13 用户明确要求）：桌面任务做到一半被墙钟
    #   砍掉，比多烧一点 token 更难接受。取消硬上限后仍有三个刹车，且都
    #   只看"有没有在推进"、不看跑了多久：
    #     ① 软熔断：同工具同参数重复 max_same_call_repeat 次
    #     ② 连续错误：errors_used ≥ max_errors
    #     ③ 无进展终止：反思连续判定零进展（streak≥3）
    #   想恢复上限就设环境变量，例如 LOOM_DESKTOP_MAX_SECONDS=900。
    desktop_max_seconds: float = 0.0
    desktop_max_turns: int = 0
    desktop_max_tool_calls: int = 0

    # ---- 预算有进展自动续期（长任务默认不设续期次数上限）----------------
    # 仍在有效推进且无循环/冲突/连续出错时，自动同步扩展轮次 / 工具调用 / 秒数；
    # max_extensions = -1 表示有进展就一直续，0 表示禁止，正整数 N 表示最多续 N 次。
    budget_extend_enabled: bool = True
    budget_extend_turns: int = 10
    budget_extend_tool_calls: int = 20
    budget_extend_seconds: float = 180.0
    budget_max_extensions: int = -1

    # ---- 主模型视觉输入（对比表 #12）-------------------------------------
    # ★ 默认 **False**：本机实测 spark-x2.6 接受 image_url 的请求格式（200），
    #   但模型自述"无法读取该图像的视觉内容" —— 协议通、模型没有视觉能力。
    #   打开前请确认目标模型真的支持图片输入，否则只会白占请求体积。
    # ★ 换成视觉模型（如 qwen-vl / gpt-4o）后，把 LOOM_MAIN_VISION 设成 1 即可启用，
    #   图片会直接进主对话，不必再经 vision_look 中转。
    main_vision: bool = False
    # 上下文里最多保留几张图；更早的卸载成文本占位符（1M 上下文下默认保留 24 张，避免多视图反复重载并保护 KV 前缀缓存）
    image_keep_recent: int = 24

    # ---- 上下文压缩（第五批）-------------------------------------------
    # ★ 模型上下文长度（tokens）：默认由前端「模型配置」面板设置（也可用 LOOM_CONTEXT_WINDOW
    #   指定启动默认值）；> 0 时按真实 prompt_tokens 达到约 80% 触发压缩，避免推理链字符虚报。
    context_window: int = DEFAULT_CONTEXT_WINDOW
    # ★ 兜底字符阈值（仅当 context_window == 0 或单元测试显式指定时生效）。
    compact_max_chars: int = 60_000
    compact_keep_turns: int = 3
    # 单轮字符数超过此值就提前压一次（仅在字符兜底模式生效）
    compact_long_turn_chars: int = 20_000

    # ---- 编排引擎（Wave 3 瘦内核默认）-----------------------------------
    # loop = 轻量单循环内核（Wave 3 起为**默认**，零 LangGraph 启动开销）；
    # legacy = loop 的兼容别名；graph = 可选 LangGraph 适配层（显式开启）。
    orchestrator: str = "loop"

    # ---- Fast-Path / 反思 / 验证模式（Wave 3 默认关闭 REFLECT）-----------
    fast_path: bool = True
    reflect_mode: str = "never"        # never（默认关闭）| auto（按需）| always（每轮）
    reflect_every_n_turns: int = 4
    verification_mode: str = "auto"    # auto（Stop Hooks 优先，无则兜底启发式）| hooks | heuristic | off

    @classmethod
    def from_env(cls) -> "BudgetConfig":
        return cls(
            orchestrator=validate_orchestrator(_env("LOOM_ORCHESTRATOR", "loop")),
            fast_path=_env_int("LOOM_FAST_PATH", 1) != 0,
            reflect_mode=validate_reflect_mode(_env("LOOM_REFLECT_MODE", "never")),
            reflect_every_n_turns=max(0, _env_int("LOOM_REFLECT_INTERVAL", 4)),
            verification_mode=validate_verification_mode(_env("LOOM_VERIFICATION_MODE", "auto")),
            context_window=max(0, _env_int("LOOM_CONTEXT_WINDOW", DEFAULT_CONTEXT_WINDOW)),
            compact_max_chars=_env_int("LOOM_COMPACT_CHARS", 60_000),
            compact_keep_turns=_env_int("LOOM_COMPACT_KEEP_TURNS", 3),
            compact_long_turn_chars=_env_int("LOOM_COMPACT_LONG_TURN", 20_000),
            main_vision=_env_int("LOOM_MAIN_VISION", 0) != 0,
            image_keep_recent=_env_int("LOOM_IMAGE_KEEP", 24),
            max_turns=_env_int("LOOM_MAX_TURNS", 20),
            max_seconds=_env_float("LOOM_MAX_SECONDS", 300.0),
            max_tool_calls=_env_int("LOOM_MAX_TOOL_CALLS", 40),
            max_same_call_repeat=_env_int("LOOM_MAX_SAME_CALL_REPEAT", 3),
            max_errors=_env_int("LOOM_MAX_ERRORS", 5),
            approval_timeout_s=_env_float("LOOM_APPROVAL_TIMEOUT", 180.0),
            min_evidence=_env_int("LOOM_MIN_EVIDENCE", 1),
            desktop_max_seconds=_env_float("LOOM_DESKTOP_MAX_SECONDS", 0.0),
            desktop_max_turns=_env_int("LOOM_DESKTOP_MAX_TURNS", 0),
            desktop_max_tool_calls=_env_int("LOOM_DESKTOP_MAX_TOOL_CALLS", 0),
            budget_extend_enabled=_env_int("LOOM_BUDGET_EXTEND", 1) != 0,
            budget_extend_turns=max(0, _env_int("LOOM_BUDGET_EXTEND_TURNS", 10)),
            budget_extend_tool_calls=max(0, _env_int("LOOM_BUDGET_EXTEND_TOOL_CALLS", 20)),
            budget_extend_seconds=_env_float("LOOM_BUDGET_EXTEND_SECONDS", 180.0),
            budget_max_extensions=_env_int("LOOM_BUDGET_MAX_EXTENSIONS", -1),
        )


# --------------------------------------------------------------------------- #
# 工具 / 安全
# --------------------------------------------------------------------------- #
# 敏感文件名（审批时高亮警示；v0.1 仍允许（需批准），未来可升级为硬拒绝）
SENSITIVE_NAMES: set[str] = {
    ".env",
    ".env.local",
    ".env.production",
    "id_rsa",
    "id_ed25519",
    "credentials",
    "credentials.json",
    "secrets.json",
    ".npmrc",
    ".pypirc",
    ".netrc",
}

# 敏感目录（在其中的文件一律视为敏感）
SENSITIVE_DIR_PARTS: set[str] = {
    ".ssh",
    ".aws",
    ".gnupg",
    ".git",          # .git 内部文件不该被 Agent 随手改
}

# 读取时直接跳过的大目录 / 重目录（list_files 用）
IGNORED_DIR_NAMES: set[str] = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
    "target",
    ".idea",
    ".vscode",
    ".loom_backup",
    ".loom_checkpoints",
    ".loom_spill",
}

# 单文件读取上限（字符）。超过则截断 —— 防止一个巨大文件吃掉全部上下文预算
MAX_READ_CHARS: int = 40_000

# 单次工具结果写入上下文的上限（字符）
MAX_TOOL_RESULT_CHARS: int = 8_000

# 覆盖写入前的备份目录（相对于工作区根）
BACKUP_DIR_NAME: str = ".loom_backup"


# --------------------------------------------------------------------------- #
# Spill 溢出存储（对齐 DeepSeek Harness dsh-spill-policy）
# --------------------------------------------------------------------------- #

#: 工具结果超过此字符数 → 触发 spill（完整存盘 + head/tail 保留）
SPILL_MAX_INLINE_CHARS: int = 12_000

#: spill 存储根目录（相对于工作区根）
SPILL_DIR_NAME: str = ".loom_spill"

#: 是否启用 spill（默认开；关闭则退化为旧行为：纯截断）
SPILL_ENABLED: bool = True

#: 工具结果修剪器：超过此字符数的历史 tool 消息 → 修剪中间部分
PRUNE_THRESHOLD_CHARS: int = 8_192
#: 修剪时保留开头字符数
PRUNE_HEAD_CHARS: int = 4_096
#: 修剪时保留结尾字符数
PRUNE_TAIL_CHARS: int = 1_024


# --------------------------------------------------------------------------- #
# 命令执行沙箱（Docker）
# --------------------------------------------------------------------------- #
@dataclass
class SandboxConfig:
    """
    沙箱容器的限制条件。

    ★ 这些值决定「Agent 的任意命令最多能伤到哪儿」。
      模型无权修改其中任何一项 —— 它只能给 command / args / cwd / timeout。
    ★ network 刻意**不开放环境变量**：想联网必须改代码，
      这样"某次调试临时开个网"不会悄悄变成默认行为。
    """

    image: str = "loom-sandbox:py312"     # 由 dev/Dockerfile.sandbox 构建；也可填 python@sha256:...
    docker_bin: str = "docker"
    enabled: bool = True                  # False = 直接拒绝执行（不是改在宿主机跑）

    network: str = "none"
    user: str = "1000:1000"               # 非 root
    memory: str = "512m"
    cpus: str = "1.0"
    pids_limit: int = 128
    tmpfs_size: str = "64m"
    workspace_mount: str = "/workspace"   # 工作区在容器内的固定挂载点

    default_timeout_s: int = 60
    max_timeout_s: int = 300
    max_output_bytes: int = 16_384        # 单条流（stdout / stderr 各自）上限

    @classmethod
    def from_env(cls) -> "SandboxConfig":
        return cls(
            image=_env("LOOM_SANDBOX_IMAGE", "loom-sandbox:py312"),
            docker_bin=_env("LOOM_DOCKER_BIN", "docker") or "docker",
            enabled=_env("LOOM_SANDBOX_ENABLED", "1").lower() not in ("0", "false", "off", "no"),
            memory=_env("LOOM_SANDBOX_MEMORY", "512m"),
            cpus=_env("LOOM_SANDBOX_CPUS", "1.0"),
            pids_limit=_env_int("LOOM_SANDBOX_PIDS", 128),
            tmpfs_size=_env("LOOM_SANDBOX_TMPFS", "64m"),
            default_timeout_s=_env_int("LOOM_SANDBOX_TIMEOUT", 60),
            max_timeout_s=_env_int("LOOM_SANDBOX_MAX_TIMEOUT", 300),
            max_output_bytes=_env_int("LOOM_SANDBOX_MAX_OUTPUT", 16_384),
        )


# --------------------------------------------------------------------------- #
# 项目知识检索（M3）
# --------------------------------------------------------------------------- #
def default_index_path() -> str:
    """索引库默认位置：`sandbox/index/knowledge.db`（运行期产物，不进版本库）。"""
    return str(PROJECT_ROOT / "sandbox" / "index" / "knowledge.db")


@dataclass
class RagConfig:
    """
    检索配置。

    ★ enabled 与 db_path 是两件事：
      · enabled=False       → 整个能力关闭（不建库、不注册工具、不预检索）
      · db_path=""          → 视为不可用（多为测试/只读场景显式关掉）
    这两条都要能被环境变量控制，否则"临时关掉检索"就得改代码。

    ★ auto_prefetch 控制"任务开始时是否自动检索用户目标"：
      关掉后只剩 search_docs 工具（由模型按需调用）——这是 A/B 对比的开关。
    """

    enabled: bool = True
    db_path: str = field(default_factory=default_index_path)
    auto_prefetch: bool = False
    top_k: int = 4
    max_chars_per_hit: int = 700
    max_context_chars: int = 2_600
    chunk_chars: int = 1_200
    max_chunks_per_file: int = 60
    max_file_bytes: int = 262_144
    max_files: int = 400

    # ---- 混合检索（M6）--------------------------------------------------
    # embed: off = 只用 FTS5 关键词；onnx = 本地 fastembed（需装 fastembed）
    # retrieval: 默认检索模式（keyword | hybrid | semantic），工具可覆盖
    embed: str = "off"
    embed_model: str = "BAAI/bge-small-zh-v1.5"
    embed_cache: str = ""
    embed_batch: int = 32
    retrieval: str = "hybrid"
    hybrid_candidates: int = 20      # 每一路各取多少条候选再融合
    rrf_k: int = 60                  # RRF 的平滑常数（业界常用 60）

    @property
    def vectors_enabled(self) -> bool:
        return self.embed not in ("", "off", "none", "0", "false")

    @property
    def usable(self) -> bool:
        """是否真的可用：既要启用，也要有库路径（空路径视为关闭）。"""
        return self.enabled and bool(self.db_path)

    @classmethod
    def from_env(cls) -> "RagConfig":
        return cls(
            enabled=_env("LOOM_RAG", "1").lower() not in ("0", "false", "off", "no"),
            db_path=_env("LOOM_RAG_DB", default_index_path()),
            auto_prefetch=_env("LOOM_RAG_AUTO", "0").lower() not in ("0", "false", "off", "no"),
            top_k=max(1, _env_int("LOOM_RAG_TOP_K", 4)),
            max_chars_per_hit=max(120, _env_int("LOOM_RAG_HIT_CHARS", 700)),
            max_context_chars=max(300, _env_int("LOOM_RAG_CONTEXT_CHARS", 2_600)),
            chunk_chars=max(300, _env_int("LOOM_RAG_CHUNK_CHARS", 1_200)),
            max_chunks_per_file=max(1, _env_int("LOOM_RAG_CHUNKS_PER_FILE", 60)),
            max_file_bytes=max(4096, _env_int("LOOM_RAG_MAX_FILE_KB", 256) * 1024),
            max_files=max(1, _env_int("LOOM_RAG_MAX_FILES", 400)),
            embed=_env("LOOM_RAG_EMBED", "off").strip().lower(),
            embed_model=_env("LOOM_RAG_EMBED_MODEL", "BAAI/bge-small-zh-v1.5"),
            embed_cache=_env("LOOM_RAG_EMBED_CACHE", ""),
            embed_batch=max(1, _env_int("LOOM_RAG_EMBED_BATCH", 32)),
            retrieval=_env("LOOM_RAG_MODE", "hybrid").strip().lower(),
            hybrid_candidates=max(4, _env_int("LOOM_RAG_CANDIDATES", 20)),
            rrf_k=max(1, _env_int("LOOM_RAG_RRF_K", 60)),
        )


@dataclass
class MultiAgentConfig:
    """
    父子任务（M5）配置。

    ★ 为什么要单独收口：层级、数量、子任务预算、超时都是**安全边界**，
      散落在代码里迟早会有的地方忘检查。集中在这里，测试只需盯一处。
    """

    enabled: bool = True
    max_depth: int = 2              # 允许派生的层级（父=0，子=1；子任务再派生需 depth<max_depth）
    max_children: int = 3           # 每个父任务最多派生几个子任务
    child_max_turns: int = 8
    child_max_seconds: float = 120.0
    child_max_tool_calls: int = 12
    approval_timeout_s: float = 60.0    # 子任务里等待人工审批的超时（超时=拒绝）
    timeout_s: float = 180.0            # 单次派生的总超时（父任务不会被无限拖住）

    @classmethod
    def from_env(cls) -> "MultiAgentConfig":
        return cls(
            enabled=_env("LOOM_AGENTS", "1").lower() not in ("0", "false", "off", "no"),
            max_depth=max(1, _env_int("LOOM_AGENT_MAX_DEPTH", 2)),
            max_children=max(1, _env_int("LOOM_AGENT_MAX_CHILDREN", 3)),
            child_max_turns=max(1, _env_int("LOOM_AGENT_CHILD_TURNS", 8)),
            child_max_seconds=_env_float("LOOM_AGENT_CHILD_SECONDS", 180.0),
            child_max_tool_calls=max(1, _env_int("LOOM_AGENT_CHILD_TOOLS", 12)),
            approval_timeout_s=_env_float("LOOM_AGENT_APPROVAL_TIMEOUT", 60.0),
            timeout_s=_env_float("LOOM_AGENT_TIMEOUT", 240.0),
        )


# --------------------------------------------------------------------------- #
# Spill 溢出存储（对齐 DeepSeek Harness dsh-spill-policy）
# --------------------------------------------------------------------------- #
@dataclass
class SpillConfig:
    """
    Spill 溢出存储配置。

    当工具结果超过 max_inline_chars 时，完整内容存盘，上下文只保留 head + tail。
    关闭时退化为旧行为（纯截断）。

    ★ 和 DeepSeek Harness 的关系：本配置对应 dsh-spill-policy 的 maxInlineTokens
      + dsh-compaction-tool-result-pruner 的 thresholdChars / headChars / tailChars。
    """

    enabled: bool = True
    max_inline_chars: int = SPILL_MAX_INLINE_CHARS
    dir_name: str = SPILL_DIR_NAME
    # 工具结果修剪器（compaction 时修剪历史 tool 消息）
    prune_threshold_chars: int = PRUNE_THRESHOLD_CHARS
    prune_head_chars: int = PRUNE_HEAD_CHARS
    prune_tail_chars: int = PRUNE_TAIL_CHARS

    @classmethod
    def from_env(cls) -> "SpillConfig":
        return cls(
            enabled=_env("LOOM_SPILL", "1").lower() not in ("0", "false", "off", "no"),
            max_inline_chars=max(1000, _env_int("LOOM_SPILL_MAX_INLINE", SPILL_MAX_INLINE_CHARS)),
            dir_name=_env("LOOM_SPILL_DIR", SPILL_DIR_NAME) or SPILL_DIR_NAME,
            prune_threshold_chars=max(1024, _env_int("LOOM_PRUNE_THRESHOLD", PRUNE_THRESHOLD_CHARS)),
            prune_head_chars=max(0, _env_int("LOOM_PRUNE_HEAD", PRUNE_HEAD_CHARS)),
            prune_tail_chars=max(0, _env_int("LOOM_PRUNE_TAIL", PRUNE_TAIL_CHARS)),
        )


# Checkpoint 目录名（对齐 DeepSeek Harness dsh-session-checkpoint-policy）
CHECKPOINT_DIR_NAME: str = ".loom_checkpoints"


@dataclass
class CheckpointConfig:
    """
    Checkpoint 跨进程恢复配置（P0，对齐 DeepSeek Harness）。

    在关键执行点（模型调用前 / 工具执行前 / 每轮开始前）保存 TaskState 快照
    到本地磁盘，进程崩溃后可从最近 checkpoint 恢复。

    ★ 和 DeepSeek Harness 的关系：本配置对应 dsh-session-checkpoint-policy 的
      checkpoint 频率策略。Loom 选择**可用性优先**（fail_closed=False）：
      checkpoint 保存失败只记日志，不阻止下游执行。

    ★ 与 Spill 的区别：Spill 是"工具结果太大→存盘+截断"（省上下文），
      Checkpoint 是"整份 TaskState→存盘"（防崩溃丢状态）。两者独立。
    """

    enabled: bool = True
    # 三个 checkpoint 点（对应 DSH 的 llm/stream、tools/execute、agent/pre-step）
    before_model_call: bool = True
    before_tool_exec: bool = True
    at_turn_start: bool = True
    # 每个任务最多保留多少个历史 checkpoint（超出按 seq 裁剪最旧的）
    max_history: int = 20
    # True = 保存失败阻止下游执行（DSH 默认）；False = 只记日志（Loom 默认）
    fail_closed: bool = False
    dir_name: str = CHECKPOINT_DIR_NAME
    # ---- 自动恢复（2026-11-11 接入）----
    # 重启后扫描中断任务，判据通过（plan_resume.safe_to_resume）就自动续跑。
    # False = 只标记为可恢复，由用户手动点"继续"。
    auto_resume: bool = True
    # 快照超过这个时长就不再自动续（现场大概率已变）。<=0 = 不限制。
    resume_max_age_s: float = 86_400.0

    @classmethod
    def from_env(cls) -> "CheckpointConfig":
        return cls(
            enabled=_env("LOOM_CHECKPOINT", "1").lower() not in ("0", "false", "off", "no"),
            before_model_call=_env("LOOM_CKPT_MODEL", "1").lower() not in ("0", "false", "off", "no"),
            before_tool_exec=_env("LOOM_CKPT_TOOL", "1").lower() not in ("0", "false", "off", "no"),
            at_turn_start=_env("LOOM_CKPT_TURN", "1").lower() not in ("0", "false", "off", "no"),
            max_history=max(1, _env_int("LOOM_CKPT_MAX_HISTORY", 20)),
            fail_closed=_env("LOOM_CKPT_FAIL_CLOSED", "0").lower() in ("1", "true", "on", "yes"),
            dir_name=_env("LOOM_CKPT_DIR", CHECKPOINT_DIR_NAME) or CHECKPOINT_DIR_NAME,
            auto_resume=_env("LOOM_CKPT_AUTO_RESUME", "1").lower() not in ("0", "false", "off", "no"),
            resume_max_age_s=_env_float("LOOM_CKPT_RESUME_MAX_AGE_H", 24.0) * 3600.0,
        )


def _load_mcp_config():
    """懒加载 MCP 配置（LOOM_MCP=0 时返回 None，不读文件）。"""
    from .mcp.config import McpConfig
    cfg = McpConfig.from_env()
    return cfg if cfg.enabled else None


# --------------------------------------------------------------------------- #
# Skill 技能（对比表 #24，对齐 DSH dsh-skill / dsh-skill-filesystem）
# --------------------------------------------------------------------------- #
#: 项目级技能目录（相对工作区根）
SKILLS_PROJECT_DIR = ".loom/skills"


def default_user_skills_dir() -> str:
    """用户级技能目录：`~/.loom/skills`（跨项目可用）。"""
    return str(Path.home() / ".loom" / "skills")


def default_shared_skills_dirs() -> list[str]:
    """跨工具共享技能目录（例如 `~/.agents/skills`）。"""
    return [str(Path.home() / ".agents" / "skills")]


def default_builtin_skills_dir() -> str:
    """内置技能目录：**仓库根**下的 `skills/`（Loom 自带的示例与开发套路）。

    ★ 用 LOOM_DIR 而不是 PROJECT_ROOT：PROJECT_ROOT 是仓库的上一级
      （docs/ 所在处），内置技能要跟代码一起进版本库。
    """
    return str(LOOM_DIR / "skills")


@dataclass
class EventsConfig:
    """
    事件流落盘（对比表 #49）。

    · enabled         总开关（LOOM_EVENTS=0 → 只留内存环形缓冲，行为回到改造前）
    · retention_days  保留天数，0 = 永不清理（LOOM_EVENTS_RETENTION_DAYS，默认 30）
    · flush_interval  后台批量写间隔（秒），越大越省 IO，但"重启前最后几条"丢得越多
    · batch_size      单个事务最多写几条

    ★ 为什么默认开着：事件是**执行流的唯一证据**。不落盘的话，重启之后
      前端只能看到"任务结论"，看不到它怎么走过来的 —— 而"看清内部机制"
      正是这个项目存在的理由。
    ★ 为什么要有保留期：thinking 是流式 delta，一个长任务几千条很正常。
      不清理的话库会一直涨（实测一个中等任务约 200~600 条）。
    """

    enabled: bool = True
    retention_days: int = 30
    flush_interval: float = 0.25
    batch_size: int = 64

    @property
    def usable(self) -> bool:
        return self.enabled

    @classmethod
    def from_env(cls) -> "EventsConfig":
        return cls(
            enabled=_env("LOOM_EVENTS", "1").lower() not in ("0", "false", "off", "no"),
            retention_days=max(0, _env_int("LOOM_EVENTS_RETENTION_DAYS", 30)),
            flush_interval=max(0.01, _env_float("LOOM_EVENTS_FLUSH_S", 0.25)),
            batch_size=max(1, _env_int("LOOM_EVENTS_BATCH", 64)),
        )


@dataclass
class SkillsConfig:
    """
    Skill 技能配置（三级渐进披露：目录 → 正文 → 附带文件）。

    · enabled            总开关（LOOM_SKILLS=0 时 load_skill 工具不注册）
    · project_dir        项目级目录，相对工作区（随仓库走，优先级最高）
    · user_dir           用户级目录，默认 ~/.loom/skills
    · dirs               额外目录（LOOM_SKILLS_DIRS，用 os.pathsep 分隔）
    · builtin_dir        仓库内置 skills/（优先级最低）
    · max_body_chars     SKILL.md 正文上限，超出截断（防止一个技能撑爆上下文）
    · max_file_chars     附带文件读入上限
    · max_skills         单个根目录最多加载几个（防止误把家目录配进来）

    ★ 优先级：项目级 > 用户级 > 自定义 > 内置。**先扫到的赢**，同名技能后面的
      只记一条 skipped 记录，不覆盖 —— 否则项目里定好的约定会被全局技能悄悄改掉。
    """

    enabled: bool = True
    project_dir: str = SKILLS_PROJECT_DIR
    user_dir: str = field(default_factory=default_user_skills_dir)
    shared_dirs: list[str] = field(default_factory=list)
    dirs: list[str] = field(default_factory=list)
    builtin_dir: str = field(default_factory=default_builtin_skills_dir)
    max_body_chars: int = 24_000
    max_file_chars: int = 12_000
    max_skills: int = 64

    @property
    def usable(self) -> bool:
        return self.enabled

    @classmethod
    def from_env(cls) -> "SkillsConfig":
        raw_dirs = _env("LOOM_SKILLS_DIRS", "")
        dirs = [p for p in (seg.strip() for seg in raw_dirs.split(os.pathsep)) if p]
        raw_shared = _env("LOOM_SKILLS_SHARED_DIRS", "")
        if not raw_shared:
            shared_dirs = default_shared_skills_dirs()
        elif raw_shared.lower() in ("0", "false", "off", "none"):
            shared_dirs = []
        else:
            shared_dirs = [p for p in (seg.strip() for seg in raw_shared.split(os.pathsep)) if p]
        return cls(
            enabled=_env("LOOM_SKILLS", "1").lower() not in ("0", "false", "off", "no"),
            project_dir=_env("LOOM_SKILLS_PROJECT_DIR", SKILLS_PROJECT_DIR) or SKILLS_PROJECT_DIR,
            user_dir=_env("LOOM_SKILLS_USER_DIR", "") or default_user_skills_dir(),
            shared_dirs=shared_dirs,
            dirs=dirs,
            builtin_dir=_env("LOOM_SKILLS_BUILTIN_DIR", "") or default_builtin_skills_dir(),
            max_body_chars=max(2000, _env_int("LOOM_SKILLS_MAX_BODY", 24_000)),
            max_file_chars=max(1000, _env_int("LOOM_SKILLS_MAX_FILE", 12_000)),
            max_skills=max(1, _env_int("LOOM_SKILLS_MAX", 64)),
        )


# --------------------------------------------------------------------------- #
# 联网搜索（对比表 #21，DeepSeek Search API）
# --------------------------------------------------------------------------- #
@dataclass
class WebSearchConfig:
    """
    联网搜索（DeepSeek Search API，对齐 DSH dsh-web-deepseek-api）。

    · enabled      总开关：LOOM_WEB_SEARCH=0 可整体关闭（工具不注册）
    · api_key      优先 LOOM_WEB_SEARCH_API_KEY，否则复用 DEEPSEEK_API_KEY
    · base_url     可指向其他部署前缀（含 /v1/tools 路径前缀）
    · timeout      单次搜索超时（秒）

    ★ 任务级开关不在这里：前端"联网搜索"开关决定**每个任务**的注册表里
      有没有 web_search 工具（与 desktop 模式剔除桌面工具同一套路，
      服务端真强制，不是提示词层面）。
    """

    enabled: bool = True
    base_url: str = "https://api.deepseek.com/v1/tools"
    api_key: str = ""
    timeout: float = 20.0

    @classmethod
    def from_env(cls) -> "WebSearchConfig":
        return cls(
            enabled=_env("LOOM_WEB_SEARCH", "1").lower() not in ("0", "false", "off", "no"),
            base_url=_env("LOOM_WEB_SEARCH_BASE_URL", "https://api.deepseek.com/v1/tools"),
            api_key=_env("LOOM_WEB_SEARCH_API_KEY") or _env("DEEPSEEK_API_KEY"),
            timeout=_env_float("LOOM_WEB_SEARCH_TIMEOUT", 20.0),
        )


# --------------------------------------------------------------------------- #
# 总配置
# --------------------------------------------------------------------------- #
@dataclass
class Config:
    server: ServerConfig = field(default_factory=ServerConfig.from_env)
    model: ModelConfig = field(default_factory=ModelConfig.from_env)
    budgets: BudgetConfig = field(default_factory=BudgetConfig.from_env)
    sandbox: SandboxConfig = field(default_factory=SandboxConfig.from_env)
    rag: RagConfig = field(default_factory=RagConfig.from_env)
    # MCP（M4.1）：类型是 backend.mcp.config.McpConfig；这里用 Any + 懒加载，
    # 避免 backend.config ↔ backend.mcp.config 的循环导入。
    mcp: Any = None
    # M5：父子任务边界（层级/数量/子任务预算/超时）
    multiagent: MultiAgentConfig = field(default_factory=MultiAgentConfig.from_env)
    # Spill：溢出存储 + 工具结果修剪（对齐 DeepSeek Harness）
    spill: SpillConfig = field(default_factory=SpillConfig.from_env)
    # Checkpoint：跨进程恢复快照（P0，对齐 DeepSeek Harness dsh-session-checkpoint-policy）
    checkpoint: CheckpointConfig = field(default_factory=CheckpointConfig.from_env)
    # 联网搜索（对比表 #21）：复用 DEEPSEEK_API_KEY
    web_search: WebSearchConfig = field(default_factory=WebSearchConfig.from_env)
    # Skill 技能（对比表 #24）：三级渐进披露，按工作区扫项目级目录
    skills: SkillsConfig = field(default_factory=SkillsConfig.from_env)
    # 事件流落盘（对比表 #49）：重启后时间线还在
    events: EventsConfig = field(default_factory=EventsConfig.from_env)
    log_level: str = "INFO"

    @classmethod
    def load(cls, provider: str = "") -> "Config":
        load_dotenv_if_present()
        return cls(
            server=ServerConfig.from_env(),
            model=ModelConfig.from_env(provider),
            budgets=BudgetConfig.from_env(),
            sandbox=SandboxConfig.from_env(),
            rag=RagConfig.from_env(),
            mcp=_load_mcp_config(),
            multiagent=MultiAgentConfig.from_env(),
            spill=SpillConfig.from_env(),
            checkpoint=CheckpointConfig.from_env(),
            web_search=WebSearchConfig.from_env(),
            skills=SkillsConfig.from_env(),
            events=EventsConfig.from_env(),
            log_level=_env("LOOM_LOG_LEVEL", "INFO"),
        )


# --------------------------------------------------------------------------- #
# 日志（统一入口，避免各处 logging.basicConfig 互相打架）
# --------------------------------------------------------------------------- #
_configured = False


def setup_logging(level: str = "INFO") -> None:
    import logging

    global _configured
    if _configured:
        return
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)-7s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    # 第三方库降噪
    for noisy in ("httpx", "httpcore", "openai", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _configured = True


# --------------------------------------------------------------------------- #
# 编排引擎（M1）
# --------------------------------------------------------------------------- #
ORCHESTRATOR_LOOP = "loop"
ORCHESTRATOR_LEGACY = "legacy"
ORCHESTRATOR_GRAPH = "graph"
ORCHESTRATORS = {ORCHESTRATOR_LOOP, ORCHESTRATOR_LEGACY, ORCHESTRATOR_GRAPH}


def validate_orchestrator(value: str) -> str:
    """校验编排器配置值（loop 默认瘦内核 | legacy 兼容别名 | graph 可选 LangGraph 适配）。"""
    v = (value or "").strip().lower()
    if v not in ORCHESTRATORS:
        raise ValueError(
            f"编排器配置非法：{value!r}（合法值：{' | '.join(sorted(ORCHESTRATORS))}）"
        )
    return v


REFLECT_MODES = {"auto", "always", "never"}


def validate_reflect_mode(value: str) -> str:
    """校验反思策略配置（never=默认关闭 | auto=按需 | always=每轮）。"""
    v = (value or "").strip().lower()
    if v not in REFLECT_MODES:
        raise ValueError(
            f"反思策略配置非法：{value!r}（合法值：{' | '.join(sorted(REFLECT_MODES))}）"
        )
    return v


VERIFICATION_MODES = {"auto", "hooks", "heuristic", "off"}


def validate_verification_mode(value: str) -> str:
    """校验收尾验证策略（auto=Hooks优先/启发式兜底 | hooks=纯Hooks瘦内核 | heuristic=旧启发式 | off=关闭）。"""
    v = (value or "").strip().lower()
    if v not in VERIFICATION_MODES:
        raise ValueError(
            f"验证模式配置非法：{value!r}（合法值：{' | '.join(sorted(VERIFICATION_MODES))}）"
        )
    return v
