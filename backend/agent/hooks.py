"""
声明式生命周期 Hooks 引擎（PreToolUse / PostToolUse / Stop · Wave 3）

对齐 Claude Code Hooks 设计，将原本耦合在核心循环和 750 行正则启发式里的校验逻辑，
下沉为项目可声明、确定性执行的轻量钩子：
  - **PreToolUse**：工具通过 Policy 后、真正执行前触发；`mode="enforce"` 返回非零退出码
    或 stdout JSON `{"decision": "block", "reason": "..."}` 时阻断调用并把理由回灌给模型。
  - **PostToolUse**：工具成功执行后触发（如改完 `.py` 自动跑 `py_compile` / `ruff`）；
    输出精简附回工具结果正文，让模型在同一轮立即看到报错。
  - **Stop**：模型准备收尾 `DONE` 前触发（如改过 `*.py` 自动跑 `pytest -q`）；
    `mode="enforce"` 失败时拦截过早收尾并把真实命令输出回灌模型修复（受重试次数上限约束）。

配置发现：
  - 默认自动读取工作区 `.loom/hooks.json`（及可选全局 `~/.loom/hooks.json`）；
  - 设环境变量 `LOOM_HOOKS=0` 可全局关闭；
  - 安全守卫：`read-only` 模式下默认不执行任何 shell hook（除非单条显式 `allow_in_readonly: true`）；
    严格限工作区 `cwd`、超时截断、输出截断，并对 `{path}` 参数做安全引用。
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import logging
import os
import re
import shlex
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..tools.path_safety import PathViolation, resolve_in_workspace

log = logging.getLogger("loom.agent.hooks")

VALID_HOOK_EVENTS = ("PreToolUse", "PostToolUse", "Stop")
VALID_HOOK_MODES = ("enforce", "advisory")
DEFAULT_HOOK_TIMEOUT_S = 20.0
MIN_HOOK_TIMEOUT_S = 1.0
MAX_HOOK_TIMEOUT_S = 120.0
MAX_HOOK_OUTPUT_CHARS = 2_000


def _hooks_env_enabled() -> bool:
    raw = os.environ.get("LOOM_HOOKS", "1").strip().lower()
    return raw not in ("0", "false", "off", "no")


@dataclass
class HookRule:
    """单条生命周期 Hook 声明（shell 命令或 Python 异步/同步回调）。"""

    id: str
    event: str                       # PreToolUse | PostToolUse | Stop
    command: str = ""                # shell 命令模板（可含 {path} / {tool} / {workspace}）
    matcher: str = ""                # 正则匹配 tool_name（空 = 全部匹配）
    path_glob: str = ""              # 匹配 args.path（PreToolUse / PostToolUse）
    when_changed: str = ""           # Stop 专用：仅当改动文件命中 glob 时触发（空 = 总是触发）
    mode: str = "advisory"           # enforce（失败阻断）| advisory（仅反馈）
    timeout_s: float = DEFAULT_HOOK_TIMEOUT_S
    cwd: str = ""                    # 相对工作区子目录（空 = 工作区根）
    allow_in_readonly: bool = False
    counts_as_verification: bool = False
    callback: Callable[[dict[str, Any]], Any] | None = field(default=None, repr=False)

    def matches_tool(self, tool_name: str, rel_path: str = "") -> bool:
        if self.matcher:
            try:
                if not re.search(self.matcher, tool_name or ""):
                    return False
            except re.error:
                if self.matcher != tool_name:
                    return False
        if self.path_glob:
            norm = (rel_path or "").replace("\\", "/").lstrip("./")
            if not norm:
                return False
            base = norm.rsplit("/", 1)[-1]
            if not (fnmatch.fnmatch(norm, self.path_glob) or fnmatch.fnmatch(base, self.path_glob)):
                return False
        return True

    def matches_stop(self, changed_paths: list[str]) -> bool:
        if not self.when_changed:
            return True
        if not changed_paths:
            return False
        for p in changed_paths:
            norm = (p or "").replace("\\", "/").lstrip("./")
            base = norm.rsplit("/", 1)[-1]
            if fnmatch.fnmatch(norm, self.when_changed) or fnmatch.fnmatch(base, self.when_changed):
                return True
        return False


@dataclass
class HookOutcome:
    """单条 Hook 执行结果。"""

    hook_id: str
    event: str
    ok: bool
    blocked: bool = False
    exit_code: int = 0
    output: str = ""
    reason: str = ""
    duration_ms: int = 0
    mode: str = "advisory"
    command: str = ""
    counts_as_verification: bool = False
    skipped: bool = False

    def format_feedback(self) -> str:
        status = "阻断" if self.blocked else ("通过" if self.ok else "失败")
        body = (self.reason or self.output or "").strip()
        head = f"[Hook:{self.hook_id} · {status}]"
        return f"{head} {body}" if body else head


def _parse_hook_rule(raw: dict[str, Any], idx: int) -> HookRule | None:
    if not isinstance(raw, dict):
        return None
    if raw.get("enabled") is False:
        return None
    event = str(raw.get("event") or "").strip()
    if event not in VALID_HOOK_EVENTS:
        log.warning("跳过未知 Hook 事件类型：%r", event)
        return None
    cmd = str(raw.get("command") or "").strip()
    if not cmd:
        return None
    mode = str(raw.get("mode") or ("enforce" if event == "Stop" else "advisory")).strip().lower()
    if mode not in VALID_HOOK_MODES:
        mode = "advisory"
    try:
        timeout = float(raw.get("timeout_s", DEFAULT_HOOK_TIMEOUT_S))
    except (TypeError, ValueError):
        timeout = DEFAULT_HOOK_TIMEOUT_S
    timeout = max(MIN_HOOK_TIMEOUT_S, min(MAX_HOOK_TIMEOUT_S, timeout))
    return HookRule(
        id=str(raw.get("id") or f"hook_{idx}").strip(),
        event=event,
        command=cmd,
        matcher=str(raw.get("matcher") or "").strip(),
        path_glob=str(raw.get("path_glob") or "").strip(),
        when_changed=str(raw.get("when_changed") or "").strip(),
        mode=mode,
        timeout_s=timeout,
        cwd=str(raw.get("cwd") or "").strip(),
        allow_in_readonly=bool(raw.get("allow_in_readonly", False)),
        counts_as_verification=bool(raw.get("counts_as_verification", event == "Stop")),
    )


def load_hook_rules_from_file(path: Path) -> list[HookRule]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        log.warning("解析 Hook 配置失败 %s：%s", path, exc)
        return []
    raw_list = data.get("hooks") if isinstance(data, dict) else (data if isinstance(data, list) else [])
    if not isinstance(raw_list, list):
        return []
    out: list[HookRule] = []
    for i, item in enumerate(raw_list, 1):
        rule = _parse_hook_rule(item, i)
        if rule is not None:
            out.append(rule)
    return out


def _safe_quote(value: str) -> str:
    if os.name == "nt":
        escaped = value.replace('"', '\\"')
        return f'"{escaped}"' if any(c in value for c in " \t&|^<>()") else value
    return shlex.quote(value)


def _render_command(template: str, payload: dict[str, Any]) -> str:
    rel_path = str(payload.get("path") or "")
    tool = str(payload.get("tool") or "")
    ws = str(payload.get("workspace") or "")
    cmd = template
    if "{path}" in cmd:
        cmd = cmd.replace("{path}", _safe_quote(rel_path))
    if "{tool}" in cmd:
        cmd = cmd.replace("{tool}", _safe_quote(tool))
    if "{workspace}" in cmd:
        cmd = cmd.replace("{workspace}", _safe_quote(ws))
    return cmd


def _run_shell_sync(
    cmd: str,
    *,
    cwd: str,
    timeout_s: float,
    env: dict[str, str],
    stdin_json: str,
) -> tuple[int, str, bool]:
    try:
        proc = subprocess.run(
            cmd,
            shell=True,
            cwd=cwd,
            env=env,
            input=stdin_json,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )
        merged = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        if err:
            merged = f"{merged}\n{err}".strip() if merged else err
        if len(merged) > MAX_HOOK_OUTPUT_CHARS:
            merged = merged[:MAX_HOOK_OUTPUT_CHARS] + "\n…（Hook 输出已截断）"
        return int(proc.returncode), merged, False
    except subprocess.TimeoutExpired as exc:
        out = ""
        if exc.stdout:
            out = str(exc.stdout)[:400]
        return -1, f"Hook 执行超时（>{timeout_s:.0f}s）{('：' + out) if out else ''}", True
    except OSError as exc:
        return -1, f"Hook 启动失败：{exc}", False


def _parse_hook_json_decision(output: str) -> tuple[bool | None, str]:
    """解析 Hook 可选的末尾 JSON 决策：{"decision": "block"|"allow", "reason": "..."}。"""
    text = (output or "").strip()
    if not text:
        return None, ""
    last_line = text.splitlines()[-1].strip()
    if not (last_line.startswith("{") and last_line.endswith("}")):
        return None, ""
    try:
        obj = json.loads(last_line)
    except ValueError:
        return None, ""
    if not isinstance(obj, dict) or "decision" not in obj:
        return None, ""
    dec = str(obj.get("decision") or "").strip().lower()
    reason = str(obj.get("reason") or "").strip()
    if dec in ("block", "deny"):
        return True, reason
    if dec in ("allow", "pass"):
        return False, reason
    return None, ""


class HookEngine:
    """单任务的声明式生命周期 Hook 执行器。"""

    def __init__(self, rules: list[HookRule] | None = None, *, enabled: bool = True) -> None:
        self.rules: list[HookRule] = list(rules or [])
        self.enabled: bool = bool(enabled)

    def has_rules(self, event: str = "") -> bool:
        if not self.enabled or not self.rules:
            return False
        if not event:
            return True
        return any(r.event == event for r in self.rules)

    def has_enforcing_stop(self) -> bool:
        return self.enabled and any(r.event == "Stop" and r.mode == "enforce" for r in self.rules)

    async def _run_one(
        self,
        rule: HookRule,
        payload: dict[str, Any],
        *,
        workspace: str,
        session_mode: str,
    ) -> HookOutcome:
        if session_mode == "read-only" and rule.callback is None and not rule.allow_in_readonly:
            return HookOutcome(
                hook_id=rule.id, event=rule.event, ok=True, skipped=True,
                mode=rule.mode, reason="read-only 模式跳过 shell hook",
            )

        t0 = time.perf_counter()
        if rule.callback is not None:
            try:
                res = rule.callback(payload)
                if asyncio.iscoroutine(res) or hasattr(res, "__await__"):
                    res = await res
            except Exception as exc:  # noqa: BLE001
                ms = int((time.perf_counter() - t0) * 1000)
                return HookOutcome(
                    hook_id=rule.id, event=rule.event, ok=False,
                    blocked=(rule.mode == "enforce"), exit_code=-1,
                    output=f"{type(exc).__name__}: {exc}", reason=str(exc),
                    duration_ms=ms, mode=rule.mode, counts_as_verification=rule.counts_as_verification,
                )
            ms = int((time.perf_counter() - t0) * 1000)
            if isinstance(res, HookOutcome):
                return res
            if isinstance(res, dict):
                dec = str(res.get("decision") or "").lower()
                blocked = dec in ("block", "deny") or (rule.mode == "enforce" and res.get("ok") is False)
                ok_val = not blocked and bool(res.get("ok", True))
                return HookOutcome(
                    hook_id=rule.id, event=rule.event, ok=ok_val, blocked=blocked,
                    exit_code=0 if ok_val else 1,
                    output=str(res.get("output") or res.get("reason") or ""),
                    reason=str(res.get("reason") or ""),
                    duration_ms=ms, mode=rule.mode, counts_as_verification=rule.counts_as_verification,
                )
            ok_val = bool(True if res is None else res)
            return HookOutcome(
                hook_id=rule.id, event=rule.event, ok=ok_val,
                blocked=(not ok_val and rule.mode == "enforce"),
                exit_code=0 if ok_val else 1, duration_ms=ms, mode=rule.mode,
                counts_as_verification=rule.counts_as_verification,
            )

        # ---- Shell Hook 执行（严格工作区 cwd + 环境元数据 + 超时截断）----
        run_cwd = workspace
        if rule.cwd:
            try:
                rp = resolve_in_workspace(workspace, rule.cwd, must_exist=True)
                run_cwd = rp.absolute
            except PathViolation as exc:
                return HookOutcome(
                    hook_id=rule.id, event=rule.event, ok=False,
                    blocked=(rule.mode == "enforce"), exit_code=-1,
                    output=str(exc), reason=str(exc), mode=rule.mode,
                )

        cmd = _render_command(rule.command, payload)
        env = dict(os.environ)
        env["LOOM_HOOK_EVENT"] = rule.event
        env["LOOM_HOOK_ID"] = rule.id
        env["LOOM_HOOK_TOOL"] = str(payload.get("tool") or "")
        env["LOOM_HOOK_PATH"] = str(payload.get("path") or "")
        env["LOOM_HOOK_WORKSPACE"] = workspace
        stdin_json = json.dumps(payload, ensure_ascii=False, default=str)

        rc, output, _timed_out = await asyncio.to_thread(
            _run_shell_sync, cmd, cwd=run_cwd, timeout_s=rule.timeout_s, env=env, stdin_json=stdin_json,
        )
        ms = int((time.perf_counter() - t0) * 1000)
        json_block, json_reason = _parse_hook_json_decision(output)
        if json_block is True:
            blocked = True
            ok_val = False
        elif json_block is False:
            blocked = False
            ok_val = (rc == 0)
        else:
            ok_val = (rc == 0)
            blocked = (not ok_val) and (rule.mode == "enforce")

        reason = json_reason or (output if not ok_val else "")
        return HookOutcome(
            hook_id=rule.id, event=rule.event, ok=ok_val, blocked=blocked,
            exit_code=rc, output=output, reason=reason, duration_ms=ms,
            mode=rule.mode, command=cmd, counts_as_verification=rule.counts_as_verification,
        )

    async def run_pre_tool(
        self,
        *,
        tool_name: str,
        args: dict[str, Any],
        workspace: str,
        session_mode: str,
        task_id: str = "",
        turn: int = 0,
    ) -> list[HookOutcome]:
        if not self.has_rules("PreToolUse"):
            return []
        rel_path = str(args.get("path") or "")
        payload = {
            "event": "PreToolUse", "task_id": task_id, "turn": turn,
            "tool": tool_name, "path": rel_path, "args": args, "workspace": workspace,
        }
        outcomes: list[HookOutcome] = []
        for rule in self.rules:
            if rule.event != "PreToolUse" or not rule.matches_tool(tool_name, rel_path):
                continue
            out = await self._run_one(rule, payload, workspace=workspace, session_mode=session_mode)
            if not out.skipped:
                outcomes.append(out)
            if out.blocked:
                break
        return outcomes

    async def run_post_tool(
        self,
        *,
        tool_name: str,
        args: dict[str, Any],
        result_ok: bool,
        workspace: str,
        session_mode: str,
        task_id: str = "",
        turn: int = 0,
    ) -> list[HookOutcome]:
        if not result_ok or not self.has_rules("PostToolUse"):
            return []
        rel_path = str(args.get("path") or "")
        payload = {
            "event": "PostToolUse", "task_id": task_id, "turn": turn,
            "tool": tool_name, "path": rel_path, "args": args, "workspace": workspace,
        }
        outcomes: list[HookOutcome] = []
        for rule in self.rules:
            if rule.event != "PostToolUse" or not rule.matches_tool(tool_name, rel_path):
                continue
            out = await self._run_one(rule, payload, workspace=workspace, session_mode=session_mode)
            if not out.skipped:
                outcomes.append(out)
        return outcomes

    async def run_stop(
        self,
        *,
        changed_paths: list[str],
        workspace: str,
        session_mode: str,
        task_id: str = "",
        turn: int = 0,
        goal: str = "",
    ) -> list[HookOutcome]:
        if not self.has_rules("Stop"):
            return []
        payload = {
            "event": "Stop", "task_id": task_id, "turn": turn,
            "goal": goal, "changed_paths": list(changed_paths), "workspace": workspace,
        }
        outcomes: list[HookOutcome] = []
        for rule in self.rules:
            if rule.event != "Stop" or not rule.matches_stop(changed_paths):
                continue
            out = await self._run_one(rule, payload, workspace=workspace, session_mode=session_mode)
            if not out.skipped:
                outcomes.append(out)
        return outcomes


def load_hook_engine(
    workspace: str,
    *,
    extra_rules: list[HookRule] | None = None,
    include_global: bool = True,
    enabled: bool | None = None,
) -> HookEngine:
    """发现工作区 `.loom/hooks.json`（及可选全局 `~/.loom/hooks.json`）并合并编程规则。"""
    if enabled is None:
        enabled = _hooks_env_enabled()
    if not enabled:
        return HookEngine([], enabled=False)

    rules: list[HookRule] = []
    if include_global:
        gdir = os.environ.get("LOOM_USER_MEMORY_DIR", "").strip()
        gpath = (Path(gdir).expanduser() if gdir else (Path.home() / ".loom")) / "hooks.json"
        rules.extend(load_hook_rules_from_file(gpath))
    if workspace:
        ws_path = Path(workspace) / ".loom" / "hooks.json"
        if ws_path.is_file():
            try:
                resolve_in_workspace(workspace, ".loom/hooks.json", must_exist=True)
                rules.extend(load_hook_rules_from_file(ws_path))
            except PathViolation:
                log.warning("跳过逃逸工作区的 hooks.json：%s", ws_path)
    if extra_rules:
        rules.extend(extra_rules)
    return HookEngine(rules, enabled=True)


async def run_stop_hooks_gate(
    engine: HookEngine,
    state: Any,
    *,
    max_retries: int = 2,
) -> tuple[str, str, list[HookOutcome]]:
    """
    收尾前执行 Stop Hooks，返回 (verdict, detail, outcomes)：
      - verdict == "ok"      : 全部通过或无匹配 Stop Hook
      - verdict == "reject"  : 有 enforce Hook 失败且尚余重试机会，应回灌模型修复
      - verdict == "fail"    : 超过重试上限仍失败，应诚实按 hook_stop_failed 中止
    """
    if not engine.has_rules("Stop"):
        return "ok", "", []
    changed = sorted({
        str(c.path) for c in (getattr(state, "change_records", None) or []) if getattr(c, "path", "")
    } | {
        str(c.get("path")) for c in ((getattr(state, "audit", None) or {}).get("changed") or [])
        if isinstance(c, dict) and c.get("path")
    })
    outcomes = await engine.run_stop(
        changed_paths=changed,
        workspace=state.workspace,
        session_mode=state.session_mode,
        task_id=state.task_id,
        turn=state.turn,
        goal=state.goal,
    )
    for out in outcomes:
        if out.counts_as_verification and hasattr(state, "note_command"):
            label = f"[hook:{out.hook_id}] {out.command}" if out.command else f"[hook:{out.hook_id}]"
            state.note_command(
                label, out.exit_code, out.ok, turn=state.turn,
                stderr_tail=(out.output or out.reason or "")[-400:],
            )

    blocked = [o for o in outcomes if o.blocked]
    if not blocked:
        return "ok", "", outcomes

    detail = "\n".join(o.format_feedback() for o in blocked)
    retries = int(getattr(state, "_hook_stop_retries", 0) or 0)
    if retries < max(0, int(max_retries)):
        setattr(state, "_hook_stop_retries", retries + 1)
        return "reject", (
            f"[系统 · Stop Hook 校验未通过（第 {retries + 1}/{max_retries} 次）]\n"
            f"{detail}\n"
            "请先根据上述 Hook 报错定位并修复问题，验证通过后再作答。"
        ), outcomes
    return "fail", f"Stop Hook 校验未通过：\n{detail}", outcomes


async def check_pre_tool_hooks(
    engine: HookEngine,
    state: Any,
    tc: Any,
    bus: Any,
) -> Any:
    """运行 PreToolUse Hooks；被 enforce 阻断时返回已留痕的失败 ToolResult，否则返回 None。"""
    if not engine.has_rules("PreToolUse"):
        return None
    from ..tools.base import ErrorKind, ToolResult

    outcomes = await engine.run_pre_tool(
        tool_name=tc.name,
        args=tc.arguments,
        workspace=state.workspace,
        session_mode=state.session_mode,
        task_id=state.task_id,
        turn=state.turn,
    )
    for out in outcomes:
        if out.blocked:
            res = ToolResult.failure(
                tc.name,
                ErrorKind.PERMISSION_DENIED,
                out.format_feedback(),
                hint="该工具调用被项目 PreToolUse Hook 拦截，请按提示调整参数或方案后再试。",
                data={"hook_id": out.hook_id, "exit_code": out.exit_code},
            )
            state.record_tool_call(
                tc.id, tc.name, tc.arguments,
                ok=False, summary=res.summary, error_kind="hook_blocked",
            )
            bus.tool_result(
                tc.id, tc.name, False, res.summary, error=res.error, turn=state.turn,
            )
            return res
    return None


async def apply_post_tool_hooks(
    engine: HookEngine,
    state: Any,
    tc: Any,
    res: Any,
) -> list[HookOutcome]:
    """运行 PostToolUse Hooks，将输出反馈附着到 ToolResult 并按需写入 command_history。"""
    if res is None or not res.ok or not engine.has_rules("PostToolUse"):
        return []
    outcomes = await engine.run_post_tool(
        tool_name=tc.name,
        args=tc.arguments,
        result_ok=bool(res.ok),
        workspace=state.workspace,
        session_mode=state.session_mode,
        task_id=state.task_id,
        turn=state.turn,
    )
    notes: list[str] = []
    for out in outcomes:
        if out.counts_as_verification and hasattr(state, "note_command"):
            label = f"[hook:{out.hook_id}] {out.command}" if out.command else f"[hook:{out.hook_id}]"
            state.note_command(
                label, out.exit_code, out.ok, turn=state.turn,
                stderr_tail=(out.output or out.reason or "")[-400:],
            )
        if not out.ok or out.output or out.reason:
            notes.append(out.format_feedback())
    if notes:
        setattr(res, "_hook_feedback", "\n".join(notes))
    return outcomes
