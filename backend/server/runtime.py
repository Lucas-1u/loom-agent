"""
一个 Task 的运行时

★ 它做的事，就是 CLI 里 `run_one()` 做的事：
      造 EventBus / ApprovalManager / AgentConfig / AgentCore
      → 订阅事件
      → await core.run(...)
  **Agent Loop、Policy、Approval Manager 一行都没改。**

★ 三个状态来源要分清
────────────────────────────────────────────────────────────────
    core.state        Agent 的权威状态（TaskState）
    self.status       服务层视角的粗粒度状态（created/running/done/failed...）
    事件流             给前端看的执行过程

  落盘时以 `core.state.to_dict()` 为准（它是唯一真相），服务层只补
  session_id 之类 core 不知道的字段。

★ 为什么 started_at 单独记
────────────────────────────────────────────────────────────────
  排队中的任务 status=created、started_at=NULL。
  只有真的被调度起来（拿到并发槽位）才 mark_started() —— 
  否则"排了 3 分钟"会被误读成"任务跑了 3 分钟"。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any

from ..agent.core import AgentConfig, AgentCore
from ..agent.history_log import StoreHistorySink
from ..events import Event, EventBus
from ..models.adapter import ModelAdapter
from ..tools.registry import ToolRegistry
from .hub import EventHub
from .store import TaskStore

log = logging.getLogger("loom.server.runtime")

# 协作式取消的宽限期（秒）：给主循环一点时间自己收尾（存 checkpoint / 落盘），
# 超过就强制 cancel 掉 asyncio task。太长用户觉得"按了没反应"，
# 太短又来不及写终态。1 秒足够走完一次循环边界的收尾。
FORCE_CANCEL_GRACE_S = 1.0


class TaskRuntime:
    """单个任务的生命周期。一个实例只管一个 task_id。"""

    def __init__(
        self,
        *,
        task_id: str,
        session_id: str,
        goal: str,
        workspace: str,
        model: str,
        adapter: ModelAdapter,
        registry: ToolRegistry,
        config: AgentConfig,
        hub: EventHub,
        store: TaskStore,
        knowledge: object | None = None,
        spawner: object | None = None,
        allowed_paths: list[str] | None = None,
        forbidden_paths: list[str] | None = None,
        session_mode: str = "",
        resume_plan: Any = None,
        seed_entries: list[dict[str, Any]] | None = None,
        prior_messages: list[Any] | None = None,
        initial_steers: list[str] | None = None,
    ) -> None:
        self.task_id = task_id
        self.session_id = session_id
        self.goal = goal
        self.workspace = workspace
        self.model = model
        self.allowed_paths = list(allowed_paths) if allowed_paths else None
        self.forbidden_paths = list(forbidden_paths) if forbidden_paths else None
        # 步骤 6：权限模式（空 = 默认 workspace-write，合法值在 core.run 里校验）
        self.session_mode = str(session_mode or "")
        # Checkpoint 恢复现场（None = 全新执行）。构造时由调度器装配好传进来。
        self.resume_plan = resume_plan
        # P0-2 / P0-3 / Wave 2：分支前缀、同会话多轮前缀、排队期暂存插话
        self.seed_entries = list(seed_entries) if seed_entries else None
        self.prior_messages = list(prior_messages) if prior_messages else None
        self.initial_steers = list(initial_steers) if initial_steers else None

        self._hub = hub
        self._store = store
        self._config = config

        # ---- 每个任务独立的一套 ----
        self.bus = EventBus()
        self.bus.bind_task(task_id)
        # 能力分级门禁（pilot / reference_only）复用 ApprovalManager 的 Future 挂起-恢复
        from ..agent.approval import ApprovalManager
        self._approvals = ApprovalManager(timeout_s=getattr(config, "approval_timeout_s", 180.0))

        # Spill：溢出存储（对齐 DeepSeek Harness dsh-spill-policy）
        spill_store = None
        spill_cfg = getattr(config, "spill", None)
        if spill_cfg and getattr(spill_cfg, "enabled", False):
            from ..agent.spill import LocalSpillStore
            spill_base = os.path.join(
                self.workspace,
                getattr(spill_cfg, "dir_name", ".loom_spill"),
            )
            spill_store = LocalSpillStore(spill_base)

        # Checkpoint：跨进程恢复快照（对齐 DeepSeek Harness dsh-session-checkpoint-policy）
        checkpoint_store = None
        ckpt_cfg = getattr(config, "checkpoint", None)
        ckpt_policy = None
        if ckpt_cfg and getattr(ckpt_cfg, "enabled", False):
            from ..agent.checkpoint import (
                CheckpointPolicyConfig,
                LocalDiskCheckpointStore,
            )
            ckpt_base = os.path.join(
                self.workspace,
                getattr(ckpt_cfg, "dir_name", ".loom_checkpoints"),
            )
            checkpoint_store = LocalDiskCheckpointStore(ckpt_base)
            ckpt_policy = CheckpointPolicyConfig(
                enabled=True,
                before_model_call=getattr(ckpt_cfg, "before_model_call", True),
                before_tool_exec=getattr(ckpt_cfg, "before_tool_exec", True),
                at_turn_start=getattr(ckpt_cfg, "at_turn_start", True),
                max_history=getattr(ckpt_cfg, "max_history", 20),
                fail_closed=getattr(ckpt_cfg, "fail_closed", False),
            )

        self.core = AgentCore(
            adapter, registry, config=config, bus=self.bus,
            # M1：消息历史随任务持久化（store.task_history）
            history_sink=StoreHistorySink(self._store),
            # M3：项目知识检索（不传则无 RAG）
            knowledge=knowledge,
            # M5：子任务派生器（不传则 spawn_subtask 不可用）
            spawner=spawner,
            # Spill：溢出存储（不传则退化为纯截断）
            spill_store=spill_store,
            spill_enabled=getattr(spill_cfg, "enabled", False),
            spill_max_inline_chars=getattr(spill_cfg, "max_inline_chars", 12_000),
            prune_threshold_chars=getattr(spill_cfg, "prune_threshold_chars", 8_192),
            prune_head_chars=getattr(spill_cfg, "prune_head_chars", 4_096),
            prune_tail_chars=getattr(spill_cfg, "prune_tail_chars", 1_024),
            # Checkpoint：跨进程恢复（P0，对齐 DSH dsh-session-checkpoint-policy）
            checkpoint_store=checkpoint_store,
            checkpoint_enabled=getattr(ckpt_cfg, "enabled", False),
            checkpoint_policy=ckpt_policy,
            approvals=self._approvals,
        )

        # ---- 服务层状态 ----
        self.status: str = "created"
        self.started_at: float | None = None
        self.ended_at: float | None = None
        self.end_reason: str = ""
        self.result: str = ""

        # ---- 落盘故障（可诊断性）----
        # 落盘失败时不能只留一行日志：把故障记在这里，`/api/tasks/{id}` 能查到
        self.persist_failures: int = 0
        self.persist_error: dict[str, Any] | None = None

        # ---- 落盘顺序 ----
        # 广播前置之后，两次落盘是并发的：审批请求那次如果很慢（DB 抖动），
        # 可能晚于审批决策那次才写完，把库里的状态**写回退**。
        # 这把锁保证同一任务的状态转换按发生顺序落盘。
        self._persist_lock = asyncio.Lock()

        # 完成信号（app.py 用它判断能不能回收），也用于测试等待
        self.finished = asyncio.Event()

        self._run_task: asyncio.Task[Any] | None = None
        self._cancel_requested = False
        # 强制中止的看门狗（协作式取消超时后 cancel 掉 _run_task）
        self._force_cancel_task: asyncio.Task[Any] | None = None

    # ===================================================================== #
    # 生命周期
    # ===================================================================== #
    async def start(self) -> None:
        """
        真正开始执行。

        ★ 这里才填 started_at —— 排队期间是 NULL。
        """
        if self.status != "created":
            return

        self.status = "running"
        self.started_at = time.time()
        await self._store.mark_started(self.task_id)

        # ★ 必须在 core.run 之前订阅：否则 task.start 事件就漏了
        self.bus.subscribe(self._on_event)

        self._run_task = asyncio.create_task(self._run(), name=f"loom-task-{self.task_id}")

    async def _run(self) -> None:
        try:
            state = await self.core.run(
                self.goal,
                workspace=self.workspace,
                model_label=self.model,
                allowed_paths=self.allowed_paths,
                forbidden_paths=self.forbidden_paths,
                # ★ M2.1：必须用调度器的 task_id —— 否则历史/审计挂在另一个 id 下
                task_id=self.task_id,
                # 步骤 6：权限模式（空 = 默认 workspace-write）
                session_mode=self.session_mode,
                # 恢复现场：非空 = 接着 checkpoint 里断掉的现场继续跑
                resume=self.resume_plan,
                seed_entries=self.seed_entries,
                prior_messages=self.prior_messages,
                initial_steers=self.initial_steers,
            )

            self.status = state.status.value
            self.end_reason = state.end_reason
            self.result = state.final_answer or ""
            self.ended_at = time.time()

        except asyncio.CancelledError:
            # ★ 强制中止（用户按停止，而模型还在长思考 / 工具还在跑）。
            #
            #   这里**吞掉 CancelledError、不 re-raise**：抛出去的话，下面
            #   finally 里的 `await self._persist_final()` 会立刻被再次取消，
            #   终态就落不了盘 —— 任务会永远停在 running，重启后被当成
            #   "中断任务"再捞一遍（正是这次要修掉的体验）。
            #
            #   代价：`_run_task` 的最终状态是 finished 而不是 cancelled。
            #   没人 await 它（fire-and-forget），所以没有副作用。
            self.status = "aborted"
            self.end_reason = "cancelled"
            self.ended_at = time.time()
            log.warning("任务 %s 被强制中止（未等到循环边界）", self.task_id)
            try:
                await self._hub.publish(
                    self.task_id,
                    self.session_id,
                    Event.make(
                        "task.end",
                        {
                            "status": "aborted",
                            "answer": "任务被用户强制中止（未等到循环边界）",
                            "end_reason": "cancelled",
                            "forced": True,
                        },
                        task_id=self.task_id,
                    ),
                )
            except Exception:  # noqa: BLE001 —— 广播失败不能挡住落盘
                log.debug("强制中止时广播 task.end 失败", exc_info=True)

        except Exception as exc:  # noqa: BLE001 —— 服务层不能因为一个任务崩掉
            log.exception("任务 %s 执行异常", self.task_id)
            self.status = "failed"
            self.end_reason = "internal_error"
            self.ended_at = time.time()
            await self._hub.publish(
                self.task_id,
                self.session_id,
                Event.make(
                    "error",
                    {"kind": "internal_error", "message": f"{type(exc).__name__}: {exc}", "fatal": True},
                    task_id=self.task_id,
                ),
            )

        finally:
            try:
                await self._persist_final()
            except Exception as exc:  # noqa: BLE001
                self._record_persist_failure(
                    "final",
                    exc,
                    context=(
                        f"status={self.status}, "
                        f"turn={self.core.state.turn if self.core.state else None}；"
                        f"结论只在内存里，进程重启后不可恢复"
                    ),
                )
            self.finished.set()

    # ===================================================================== #
    # 事件桥：EventBus → hub
    # ===================================================================== #
    async def _on_event(self, ev: Event) -> None:
        """
        EventBus 的每条事件都经过这里，转给 hub 广播。

        ★ 顺序：先改内存状态 → **立刻广播** → 最后落盘。
          之前是「先落盘再广播」，有两个后果：
            ① 落盘是个真正的 await，会把广播推到后面，SSE 的到达顺序
               被数据库耗时打乱（seq 是对的，但到达乱序）；
            ② 落盘一旦抛异常，广播根本不会执行 —— 事件直接消失，
               任务内 seq 会留下一个永远补不回来的空洞。
          广播放在落盘之前，落盘失败就只影响"重启后能不能恢复"，
          不影响实时事件。

        ★ 广播本身没有 await 让出点（hub.publish 内部只有 deque.append 和
          queue.put_nowait），所以多个投递协程不会交错，
          事件顺序 == emit 顺序。

        ★ 为什么要把 `ev.task_id` 改掉？
          `AgentCore.run()` 内部会创建自己的 `TaskState`（自带一个新 task_id），
          并调用 `bus.bind_task(state.task_id)` —— 于是事件里的 task_id 是
          **Core 生成的**，和调度器分配的 task_id 不是同一个。
          对前端来说这是致命的：按 event.task_id 去 store 里查任务会找不到。

          所以这里统一改写成运行时（= 调度器/数据库）的 task_id。
          不改 Core —— 它自己的 id 在内部仍然自洽。
        """
        if ev.task_id != self.task_id:
            ev.task_id = self.task_id

        # ---- ① 服务层状态（同步，先改好，快照立刻看得到）----
        persist_status = ""
        if ev.type == "approval.request":
            self.status = "awaiting_approval"
            persist_status = "awaiting_approval"
        elif ev.type == "approval.decision":
            self.status = "running"
            persist_status = "running"
        elif ev.type == "final_answer":
            text = (ev.data or {}).get("text", "")
            if text:
                self.result = str(text)

        # ---- ② 广播：不能被落盘失败拖累 ----
        await self._hub.publish(self.task_id, self.session_id, ev)

        # ---- ③ 落盘：审批等待/恢复是"任务停在哪儿"的关键信息 ----
        if persist_status:
            try:
                await self._persist_state(persist_status)
            except Exception as exc:  # noqa: BLE001
                self._record_persist_failure(
                    f"state:{persist_status}", exc, event_type=ev.type
                )

    def _record_persist_failure(
        self,
        stage: str,
        exc: BaseException,
        *,
        event_type: str = "",
        context: str = "",
    ) -> None:
        """
        记一次落盘失败：计数 + 结构化字段 + 带堆栈的 ERROR 日志。

        ★ 不吞异常的正确姿势：
          调用方**已经**把该做的事（广播）做完了，这里的失败不影响实时事件，
          只影响"重启后能不能恢复"。但必须留下足以定位的信息：
          哪个任务、哪一步、哪类事件、什么错 —— 而不是一行 `xxx 落盘失败`。

          同时写进 `persist_error`，`GET /api/tasks/{id}` 能直接查到；
          进程还在时这是最方便的排查入口。
        """
        self.persist_failures += 1
        self.persist_error = {
            "stage": stage,
            "event_type": event_type,
            "error": f"{type(exc).__name__}: {exc}",
            "at": time.time(),
            "count": self.persist_failures,
        }
        log.error(
            "任务 %s 落盘失败（stage=%s, event=%s, 第 %d 次%s）：%s: %s",
            self.task_id,
            stage,
            event_type or "-",
            self.persist_failures,
            f", {context}" if context else "",
            type(exc).__name__,
            exc,
            exc_info=exc,
        )

    # ===================================================================== #
    # 控制
    # ===================================================================== #
    def cancel(self) -> bool:
        """
        请求取消。**两段式**（2026-11-13 改）。

        第一段：协作式 —— 置 `cancel_event`，主循环在下一个检查点自己收尾。
        第二段：看门狗 —— `FORCE_CANCEL_GRACE_S` 秒内还没停，就 `cancel()` 掉
                asyncio task，`CancelledError` 从当前 await 点直接抛出。

        ★ 为什么需要第二段：只有第一段时，模型正在长思考（一次请求几十秒）
          或工具正在跑，用户按"停止"要等到那一轮结束才有反应 —— 体感就是
          "停止被排到下一轮"。强制中止后 `_run` 会吞掉 CancelledError 并把
          终态落盘，所以任务不会永久卡在 running。

        返回 True 表示「请求已被接受」，**不代表任务已经停了**（终态看 status）。
        """
        if self.status in ("done", "aborted", "failed"):
            return False

        self._cancel_requested = True
        self.core.cancel()          # 设置 cancel_event + 取消挂起的审批
        self._schedule_force_cancel()
        return True

    # ---- 强制中止（取消的第二段）------------------------------------------
    def _schedule_force_cancel(self, delay: float = FORCE_CANCEL_GRACE_S) -> None:
        """挂一个看门狗：delay 秒后如果任务还活着，就强制 cancel。"""
        task = self._run_task
        if task is None or task.done():
            return
        if self._force_cancel_task is not None and not self._force_cancel_task.done():
            return      # 已经有看门狗在跑，不重复挂
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:        # 没有事件循环（极少见）：直接取消
            task.cancel()
            return
        self._force_cancel_task = loop.create_task(
            self._force_cancel_later(task, delay),
            name=f"loom-force-cancel-{self.task_id}",
        )

    async def _force_cancel_later(self, task: asyncio.Task[Any], delay: float) -> None:
        await asyncio.sleep(delay)
        if task.done():
            return
        log.warning(
            "任务 %s 在 %.1fs 内没有响应取消，强制中止（cancel asyncio task）",
            self.task_id, delay,
        )
        task.cancel()

    def steer(self, text: str) -> dict[str, Any]:
        """运行中向当前任务注入用户纠偏指令（直通 AgentCore.steer）。"""
        if self.status in ("done", "aborted", "failed"):
            return {
                "accepted": False,
                "reason": "task_finished",
                "state": self.status,
                "note": f"任务已结束（{self.status}），请直接作为新消息发送",
            }
        res = self.core.steer(text)
        res.setdefault("state", self.status)
        if res.get("accepted"):
            res.setdefault("note", "插话已收到，将在当前步骤结束后注入上下文")
        return res

    async def resolve_approval(self, approval_id: str, decision: str, reason: str = "") -> bool:
        """
        响应能力分级门禁发起的审批挂起（一次性 pop 唤醒挂起协程）。
        若 id 不在等待中 / 已决策 / 已超时，返回 False。
        """
        return self._approvals.resolve(approval_id, decision, reason=reason)

    async def resolve_user_input(self, ask_id: str, answers: list[dict]) -> str:
        """用户回答 ask_user 的问题。调 core 的 UserInputManager.resolve。

        返回 `answered`（有人正在等，已唤醒）/ `late`（前台已超时，答案以补充回答送达）
        / `invalid`（不存在、已回答过、pending 也过期了）。
        """
        manager = getattr(self.core, "_user_input", None)
        if manager is None:
            return "invalid"
        return manager.resolve(ask_id, answers)

    # ===================================================================== #
    # 快照
    # ===================================================================== #
    def snapshot(self) -> dict[str, Any]:
        """
        当前任务快照。

        以 `core.state.to_dict()` 为基础（它是 Agent 的权威状态），
        再补上 core 不知道的服务层字段（session_id / created_at 等）。
        """
        state = self.core.state
        base = state.to_dict() if state else {}

        # ★ 事件可用性：**看 hub 里是不是真的还有这个任务的事件**
        #   （之前这里是 `... or True` 的恒真占位，语义是错的）
        buffered = self._hub.buffered_for_task(self.task_id)

        return {
            **base,
            "task_id": self.task_id,
            "session_id": self.session_id,
            "goal": self.goal,
            "workspace": self.workspace,
            # ★ 行里的 model 可能为空（API 不指定模型），而 state.model 记的是
            #   **实际服务本次调用的模型**（模型轮换后两者会不同）。
            #   这里必须让 state 的值兜底，否则快照里的模型名永远是空/配置值。
            "model": self.model or base.get("model", "") or "",
            "status": self.status,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "end_reason": self.end_reason,
            "result": self.result,
            # ---- 事件可用性（内存视角）----
            # available=false 时前端要明确提示"事件历史不可用"，不能假装完整
            "events_available": bool(buffered),
            "events_buffered": len(buffered),
            # ---- 落盘故障（正常情况是 0 / None）----
            # 有值时说明「库里的快照可能是旧的」，排查入口就在这里
            "persist_failures": self.persist_failures,
            "persist_error": self.persist_error,
        }

    # ===================================================================== #
    # 落盘
    # ===================================================================== #
    def _state_for_persist(self) -> dict[str, Any]:
        """
        落库用的快照。

        ★ 去掉 `persist_*` 两个字段：它们是**本次进程内的诊断信息**，
          不属于 Agent 状态。留在 state_json 里会出现
          「这次成功了，但库里永远带着上次的报错」，反而误导。
          诊断信息只走 `snapshot()`（HTTP 快照）和日志。
        """
        snap = self.snapshot()
        snap.pop("persist_failures", None)
        snap.pop("persist_error", None)
        return snap

    async def _persist_state(self, status: str) -> None:
        """
        中间状态（审批等待/恢复）落盘。

        ★ 两层保护，防止"慢的旧写入"覆盖"快的新写入"：
          ① `_persist_lock`：同一任务的落盘串行执行，先发生的先写；
          ② 状态校验：真正写之前再看一眼 `self.status` —— 如果已经被更晚的
             事件推进了（比如 approval.request 的落盘还在排队，approval.decision
             已经把它推到 running），就**跳过**这次旧写入。

        只加锁不校验是不够的：`_persist_final` 写完之后，队列里可能还压着
        一条 `awaiting_approval`，它会把终态盖回去。
        """
        async with self._persist_lock:
            if self.status != status:
                return
            await self._store.save_task(
                self.task_id,
                status=status,
                state=self._state_for_persist(),
                turn=self.core.state.turn if self.core.state else None,
            )

    async def _persist_final(self) -> None:
        """终态落盘：摘要字段 + 完整快照，同一个 UPDATE。

        ★ 投影自动维护（#51）：任务结束时同步重建该任务的投影行。
          顺序是 **先刷盘、再重建** —— 最后几条事件可能还在归档队列里，
          不刷盘就直接从磁盘读事件重建，会漏掉尾部事件，投影的
          event_count / status 等字段就和事实不一致。
          投影重建失败不影响终态落盘（投影是派生查询表，可随时全量重建，
          不是事实档案），只记日志。
        """
        async with self._persist_lock:
            await self._store.save_task(
                self.task_id,
                status=self.status,
                state=self._state_for_persist(),
                end_reason=self.end_reason,
                result=self.result,
                ended_at=self.ended_at or time.time(),
                turn=self.core.state.turn if self.core.state else None,
            )
            # ---- 投影自动维护（#51）----
            try:
                await self._hub.flush_archive()
                await self._store.rebuild_projection(self.task_id)
            except Exception as exc:  # noqa: BLE001 —— 投影是派生的，失败不阻塞终态
                log.warning(
                    "任务 %s 投影重建失败（不影响终态落盘，可全量重建）：%s",
                    self.task_id, exc,
                )
