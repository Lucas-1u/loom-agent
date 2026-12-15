"""
运行时模型配置（2026-12-13）

★ 要解决的问题
──────────────────────────────────────────────────────────────
Loom 现在会打包发给别人用。让使用者去改 `.env` 再重启后端是不现实的，
但"换供应商 / 换 base_url / 换 key / 换模型"又是必须的能力（magpie 网关
下面挂了好几个模型，用户要能当场切）。

所以这里做一层**进程内的模型配置覆盖**：

    .env（启动时的 ModelConfig）        ← 只读的"默认值"
              │
              ▼
    LlmSettingsManager（本模块）        ← 可被前端 PUT /api/settings/llm 改写
              │
              ▼
    OpenAICompatAdapter（每个任务一份）

★ 三条铁律
──────────────────────────────────────────────────────────────
① **不落盘**。前端填的 key 只活在内存里。这是用户的凭据，不该被我们写进
   仓库里的 `.env`（打包发出去时 `.env` 可能跟着一起发）。重启即还原。
② **不回显**。`public()` 只给 `api_key_set: bool`，接口永不返回 key 原文。
③ **只影响下一个任务**。正在跑的任务已经在用自己的 adapter —— 半路换模型
   会让它前半段用一个模型的上下文、后半段用另一个，行为不可预测。
   这一点和 `sessionMode` / `webSearch` 的语义一致：改的是"下一条"。
"""

from __future__ import annotations

import logging
import os
from dataclasses import replace
from typing import Any

from ..config import MODEL_PRESETS, ModelConfig, RuntimeModelConfig
from ..models.adapter import ModelAdapter, ModelError
from ..models.openai_compat import OpenAICompatAdapter
from ..models.vision import VisionConfig

log = logging.getLogger("loom.server.llm_settings")

# 缓存几份 adapter（见 LlmSettingsManager.__init__ 里的说明）
_MAX_CACHED_ADAPTERS = 8


class LlmSettingsError(ValueError):
    """配置非法（前端要能看到具体是哪个字段不对）。"""

    def __init__(self, field: str, note: str) -> None:
        super().__init__(note)
        self.field = field
        self.note = note

    def to_dict(self) -> dict[str, Any]:
        return {"field": self.field, "note": self.note}


class LlmSettingsManager:
    """持有"当前生效的模型配置"，并按需造 adapter。

    只存**一份**：`self._current`。没有覆盖时它就是 `.env` 的值。
    """

    def __init__(self, base: ModelConfig, *, main_vision: bool = False) -> None:
        self._base = base
        self._default_main_vision = bool(main_vision)
        # 启动时的默认值快照（config.py 里已经存好了；老调用方没存就现补）
        if not base.default_provider:
            base.default_provider = base.provider
            base.default_base_url = base.base_url
            base.default_api_key = base.api_key
            base.default_model = base.model
            base.default_models = list(base.models)

        self._current = RuntimeModelConfig(
            provider=base.provider,
            base_url=base.base_url,
            api_key=base.api_key,
            model=base.model,
            preset_models=self._preset_models(base.provider, base.models),
            main_vision=self._default_main_vision,
        )
        self._overridden = False
        # ★ 按 key 缓存**多份** adapter，而不是只留最后一份：
        #   任务 A 选模型 X、任务 B 选模型 Y 会交替启动，只缓存一份的话
        #   每次切换都新建实例，adapter 里"哪些模型已判死"的轮换记忆
        #   就被反复清零了（那正是它存在的原因）。
        #   上限 8 份：模型选择是人工操作，不会真的转出 8 个以上。
        self._adapters: dict[str, ModelAdapter] = {}
        self._adapter_order: list[str] = []

    # ===================================================================== #
    # 读
    # ===================================================================== #
    @property
    def base(self) -> ModelConfig:
        return self._base

    @property
    def current(self) -> RuntimeModelConfig:
        return self._current

    @property
    def overridden(self) -> bool:
        return self._overridden

    def public(self) -> dict[str, Any]:
        """给前端的完整视图（永远不含密钥原文）。"""
        return {
            **self._current.public(),
            "overridden": self._overridden,
            # 「恢复默认」要显示默认值是什么，用户才知道点了会回到哪
            "default": {
                "provider": self._base.default_provider,
                "base_url": self._base.default_base_url,
                "model": self._base.default_model,
                "api_key_set": bool(self._base.default_api_key),
                "preset_models": self._preset_models(
                    self._base.default_provider, self._base.default_models
                ),
                "main_vision": self._default_main_vision,
            },
            "presets": self._catalog(),
        }

    # ===================================================================== #
    # 写
    # ===================================================================== #
    def update(
        self,
        *,
        provider: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        clear_api_key: bool = False,
        main_vision: bool | None = None,
    ) -> dict[str, Any]:
        """改配置。只改传进来的字段，没传的保持原样。

        ★ `api_key` 的特殊语义：
            · 不传 / 传 None → 保持原值（前端不知道原值，不能让它被"空"覆盖）
            · 传 ""          → 保持原值（输入框留空 = 不改）
            · 传非空字符串    → 覆盖
            · clear_api_key=true → 显式清空（回到"该供应商没有 key"的状态）
        """
        nxt = replace(self._current)

        if provider is not None and provider.strip():
            pid = provider.strip().lower()
            if pid not in MODEL_PRESETS:
                raise LlmSettingsError(
                    "provider",
                    f"未知供应商「{pid}」；可选：{' / '.join(MODEL_PRESETS)}",
                )
            if pid != nxt.provider:
                # 换供应商：base_url / 候选模型跟着预设走（用户随后可以再手改）
                spec = MODEL_PRESETS[pid]
                nxt.provider = pid
                nxt.base_url = spec["base_url"] or nxt.base_url
                nxt.model = spec["model"] or nxt.model
                nxt.preset_models = list(spec.get("models") or [])
                if main_vision is None:
                    nxt.main_vision = bool(spec.get("main_vision", False))
                # 换供应商后旧 key 属于别家，不能继续用
                nxt.api_key = ""
                # ★ 但"新供应商的 key 在环境里"是完全正常的场景（.env 里
                #   BAILIAN_API_KEY 和 DEEPSEEK_API_KEY 都填着，只是启动时
                #   用的是 bailian）。此时自动接上，别逼用户再手抄一遍。
                #   界面上仍然只显示"已设置"，回显的是布尔值。
                inherited = self._env_key_of(pid)
                if inherited:
                    nxt.api_key = inherited

        if base_url is not None and base_url.strip():
            nxt.base_url = base_url.strip()

        if model is not None and model.strip():
            nxt.model = model.strip()

        if clear_api_key:
            nxt.api_key = ""
        elif api_key is not None and api_key.strip():
            nxt.api_key = api_key.strip()

        if main_vision is not None:
            nxt.main_vision = bool(main_vision)

        # ---- 校验：宁可在保存时报错，也不要在任务跑到一半才炸 ----
        if not nxt.base_url:
            raise LlmSettingsError("base_url", "供应商地址不能为空（例如 http://127.0.0.1:3425/v1）")
        if not nxt.base_url.lower().startswith(("http://", "https://")):
            raise LlmSettingsError("base_url", "供应商地址必须以 http:// 或 https:// 开头")
        if not nxt.model:
            raise LlmSettingsError("model", "模型名不能为空")

        spec = MODEL_PRESETS.get(nxt.provider) or {}
        if not nxt.api_key and not spec.get("key_optional"):
            # 非本地网关必须有 key —— 但允许"保存了但还没填"，只是提示
            log.info("供应商 %s 尚未填写 API Key（保存成功，调用时会失败）", nxt.provider)

        # magpie 这类不校验 key 的网关：SDK 不接受空 key，塞占位值
        if not nxt.api_key and spec.get("key_optional"):
            nxt.api_key = "loom-local"

        self._current = nxt
        self._overridden = True
        self._adapters.clear()        # 旧配置的 adapter 全部作废
        self._adapter_order.clear()
        log.info(
            "模型配置已更新：provider=%s base_url=%s model=%s api_key=%s main_vision=%s",
            nxt.provider, nxt.base_url, nxt.model,
            "已设置" if nxt.api_key else "空", nxt.main_vision,
        )
        return self.public()

    def reset(self) -> dict[str, Any]:
        """回到 .env 的默认值。"""
        self._current = RuntimeModelConfig(
            provider=self._base.default_provider,
            base_url=self._base.default_base_url,
            api_key=self._base.default_api_key,
            model=self._base.default_model,
            preset_models=self._preset_models(
                self._base.default_provider, self._base.default_models
            ),
            main_vision=self._default_main_vision,
        )
        self._overridden = False
        self._adapters.clear()
        self._adapter_order.clear()
        log.info("模型配置已恢复默认：%s / %s", self._current.provider, self._current.model)
        return self.public()

    # ===================================================================== #
    # adapter
    # ===================================================================== #
    def get_adapter(self, model: str = "") -> ModelAdapter:
        """取当前配置对应的 adapter。

        ★ 为什么要缓存：adapter 里有「哪些模型已判死」的状态（`_dead_models`），
          每个任务新建一份会让轮换记忆丢失。所以同一份配置复用同一个实例 ——
          但配置一改就换新的（旧实例的候选模型列表已经过期了）。

        ★ `model` 非空时：在该配置下指定主模型（前端切模型用）。
          同一个 base_url + api_key 只是换 model，仍然复用同一个 client，
          只把 `model` 顶到候选列表第一位。
        """
        cfg = self._current
        wanted = (model or cfg.model or "").strip()
        key = f"{cfg.provider}|{cfg.base_url}|{cfg.api_key}|{wanted}"

        cached = self._adapters.get(key)
        if cached is not None:
            return cached

        # 候选列表：指定的模型排第一，其余保留（失败时还能轮换）
        models = [wanted] + [
            m for m in (cfg.preset_models or []) if m and m != wanted
        ] if wanted else list(cfg.preset_models)

        adapter = OpenAICompatAdapter(
            provider=cfg.provider,
            model=wanted,
            base_url=cfg.base_url,
            api_key=cfg.api_key,
            temperature=self._base.temperature,
            timeout_s=self._base.timeout_s,
            max_retries=self._base.max_retries,
            models=models,
        )
        self._adapters[key] = adapter
        self._adapter_order.append(key)
        while len(self._adapter_order) > _MAX_CACHED_ADAPTERS:
            self._adapters.pop(self._adapter_order.pop(0), None)
        return adapter

    def get_vision_config(self, *, explicit_override: VisionConfig | None = None) -> VisionConfig:
        """解析当前生效的视觉模型配置。

        优先级：显式独立视觉配置（LOOM_VISION_MODEL） > 当前主模型（启用 main_vision 时）。
        """
        if explicit_override is not None and explicit_override.usable:
            return explicit_override
        cfg = self._current
        if cfg.main_vision and cfg.base_url and cfg.model:
            spec = MODEL_PRESETS.get(cfg.provider) or {}
            api_key = cfg.api_key or ("loom-local" if spec.get("key_optional") else "")
            if not api_key:
                return VisionConfig()
            timeout_raw = getattr(self._base, "timeout_s", 60.0) or 60.0
            try:
                timeout_s = max(60.0, float(timeout_raw))
            except (TypeError, ValueError):
                timeout_s = 60.0
            return VisionConfig(
                model=cfg.model,
                base_url=cfg.base_url,
                api_key=api_key,
                timeout_s=timeout_s,
                temperature=0.2,
            )
        return VisionConfig()

    def describe(self) -> dict[str, Any]:
        """健康检查用的精简视图（/api/health 的 provider / model）。"""
        return {
            "provider": self._current.provider,
            "model": self._current.model,
            "base_url": self._current.base_url,
            "main_vision": bool(self._current.main_vision),
            "overridden": self._overridden,
        }

    def is_configured(self) -> bool:
        """真能用吗：有地址、有模型、并且（非本地网关时）有 key。"""
        cfg = self._current
        if not cfg.base_url or not cfg.model:
            return False
        spec = MODEL_PRESETS.get(cfg.provider) or {}
        if spec.get("key_optional"):
            return True
        return bool(cfg.api_key)

    # ===================================================================== #
    # 内部
    # ===================================================================== #
    @staticmethod
    def _env_key_of(provider: str) -> str:
        """环境里该供应商的 key（没配就是空串）。只在换供应商时读一次。"""
        spec = MODEL_PRESETS.get(provider) or {}
        env_name = str(spec.get("key_env") or "")
        if not env_name:
            return ""
        return os.environ.get(env_name, "").strip()

    @staticmethod
    def _preset_models(provider: str, fallback: list[str] | None) -> list[str]:
        """该供应商的候选模型：预设优先，其次启动时 .env 里配的。"""
        spec = MODEL_PRESETS.get(provider) or {}
        models = list(spec.get("models") or [])
        for m in (fallback or []):
            if m and m not in models:
                models.append(m)
        return models

    @staticmethod
    def _catalog() -> list[dict[str, Any]]:
        return [
            {
                "id": pid,
                "label": spec["label"],
                "base_url": spec["base_url"],
                "model": spec["model"],
                "models": list(spec.get("models") or []),
                "key_env": spec["key_env"],
                "key_optional": bool(spec.get("key_optional")),
                "local": bool(spec.get("local")),
                "main_vision": bool(spec.get("main_vision", False)),
                "tip": spec["tip"],
            }
            for pid, spec in MODEL_PRESETS.items()
        ]


__all__ = ["LlmSettingsError", "LlmSettingsManager", "ModelError"]
