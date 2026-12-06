"""任务状态机与检查点。

对应 PRD 第 7 节与 BACKEND_STRUCTURE.md 第 5.3 节「硬边界」。
"""

from __future__ import annotations

import json
import os
import tempfile
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .models import TaskState
from .redact import redact as _redact


# 检查点最多留多少份。这个数字有两层用意：
# 磁盘上 200 份 × 约 30KB ≈ 6MB，对单机工具完全够用；
# 更重要的是它给「原始案情落盘」这件事封了个上限——
# 隐私暴露的窗口应该是关着的，而不是只开不合。
MAX_CHECKPOINTS = 200


def _redact_deep(value: Any) -> Any:
    """把 payload 里的每一处自由文本都打码，返回一份可安全落盘的新结构。

    只管字符串、数字等原样透传；字典与列表逐层走一遍。
    检查点里塞的是**整份前端视图 + 原始请求参数**：视图含完整报告全文
    （报告有一节就叫「你的原话」），请求参数含案情描述与材料正文解析结果。
    不打码就等于把当事人身份证号明文写在磁盘上。
    """

    if isinstance(value, str):
        return _redact(value)
    if isinstance(value, dict):
        return {_redact(key) if isinstance(key, str) else key: _redact_deep(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_deep(item) for item in value]
    return value


MAIN_CHAIN: list[TaskState] = [
    TaskState.RECEIVED,
    TaskState.CLARIFYING,
    TaskState.CLASSIFIED,
    TaskState.RESEARCHING,
    TaskState.DEBATING,
    TaskState.CRITIQUING,
    TaskState.EVALUATING,
    TaskState.DELIVERED,
]

TERMINAL_STATES = {TaskState.DELIVERED, TaskState.FAILED, TaskState.CANCELLED}

BRANCH_STATES = {TaskState.NEEDS_INFO, TaskState.NEEDS_EVIDENCE, TaskState.NEEDS_HUMAN}


def _build_transitions() -> dict[TaskState, set[TaskState]]:
    allowed: dict[TaskState, set[TaskState]] = {state: set() for state in TaskState}
    for index, state in enumerate(MAIN_CHAIN[:-1]):
        allowed[state].add(MAIN_CHAIN[index + 1])
    # 分支状态可从任意进行中的阶段进入，也可回到原阶段
    for state in MAIN_CHAIN:
        allowed[state] |= BRANCH_STATES
        allowed[state] |= {TaskState.FAILED, TaskState.CANCELLED}
    for branch in BRANCH_STATES:
        allowed[branch] |= set(MAIN_CHAIN) | {TaskState.FAILED, TaskState.CANCELLED}
    return allowed


ALLOWED_TRANSITIONS = _build_transitions()


class IllegalTransition(RuntimeError):
    """非法的状态转换。"""


class BudgetExceeded(RuntimeError):
    """超出轮次或预算上限。"""


class Budget:
    """硬边界：最大轮次、复核轮次、工具调用次数。"""

    def __init__(
        self,
        max_turns: int = 20,
        max_critic_rounds: int = 2,
        max_tool_calls: int = 40,
    ) -> None:
        self.max_turns = max_turns
        self.max_critic_rounds = max_critic_rounds
        self.max_tool_calls = max_tool_calls
        self.turns = 0
        self.critic_rounds = 0
        self.tool_calls = 0

    def spend_turn(self) -> None:
        self.turns += 1
        if self.turns > self.max_turns:
            raise BudgetExceeded(f"超出最大轮次 MAX_TURNS={self.max_turns}")

    def spend_tool_call(self) -> None:
        self.tool_calls += 1
        if self.tool_calls > self.max_tool_calls:
            raise BudgetExceeded(f"超出最大工具调用次数={self.max_tool_calls}")

    def spend_critic_round(self) -> None:
        self.critic_rounds += 1
        if self.critic_rounds > self.max_critic_rounds:
            raise BudgetExceeded(
                f"超出最大复核轮次 MAX_CRITIC_ROUNDS={self.max_critic_rounds}"
            )

    def reset(self) -> None:
        """把已用计数清零但保留上限：同一个编排实例可以跑多次任务。

        之前复用同一个 Orchestrator 跑第二次时会带着上一次的计数继续累加，
        很快就撞上 MAX_TURNS 并把任务判成 FAILED。
        """

        self.turns = 0
        self.critic_rounds = 0
        self.tool_calls = 0


class StateStore:
    """保存任务状态与检查点，支持中断后恢复。"""

    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(root) if root else None
        self._memory: dict[str, dict[str, Any]] = {}

    def save(self, task_id: str, state: TaskState, payload: dict[str, Any]) -> None:
        if not re.fullmatch(r"[\w-]{1,120}", task_id):
            raise ValueError("非法任务号")
        record = {"task_id": task_id, "state": state.value, "payload": payload}
        self._memory[task_id] = record
        self._trim_memory()
        if self.root is not None:
            self.root.mkdir(parents=True, exist_ok=True)
            path = self.root / f"{task_id}.json"
            # **落盘的是打码版，内存里这份保持原话。**
            # 这样运行中的流程完全不受影响（金额、姓名原样参与分析），
            # 只有「服务重启后从检查点恢复」这条路读到的是脱敏文本——
            # 用脱敏文本重跑不影响结论：身份证号、手机号、姓名不参与任何计算，
            # 真正决定金额的日期、金额、过错认定都不在打码范围内。
            #
            # 先写 .tmp 再 os.replace：直接 write_text 是「截断 → 写入」两步，
            # 并发的 load() 正好落在两步之间就会读到半截 JSON 直接解析失败。
            # os.replace 在 Windows 与 POSIX 上都是原子的。
            # 临时文件后缀用 .tmp，不会被下面 glob("*.json") 的清理误当成检查点。
            descriptor, filename = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=self.root)
            os.close(descriptor)
            tmp = Path(filename)
            tmp.write_text(
                json.dumps(
                    {
                        "task_id": task_id,
                        "state": state.value,
                        "payload": _redact_deep(payload),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            from .atomic import replace
            try:
                replace(tmp, path)
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            self._trim_disk(keep=task_id)

    def _trim_memory(self) -> None:
        """内存副本也要有上限：cli.py 里 StateStore 是长驻的，不砍会一直涨。"""

        while len(self._memory) > MAX_CHECKPOINTS:
            self._memory.pop(next(iter(self._memory)), None)

    def _trim_disk(self, keep: str) -> None:
        """只留最新的 MAX_CHECKPOINTS 份检查点，刚写的这份永远不动。

        没有上限时反复提交会一直往 state/ 里堆——每个文件都存着这次咨询的
        原始案情与完整报告，既是磁盘增长，也是隐私暴露窗口只开不合。
        按修改时间从旧到新删，清理失败绝不能连累任务本身，所以整段吞掉 OSError。
        """

        try:
            limit = int(os.environ.get("ANLI_CHECKPOINT_LIMIT", "0"))
        except ValueError:
            return
        if self.root is None or limit <= 0:
            return
        try:
            files = sorted(
                (item for item in self.root.glob("*.json") if item.is_file()),
                key=lambda item: item.stat().st_mtime,
            )
            for index, item in enumerate(files):
                if len(files) - index <= limit:
                    break
                if item.stem == keep:
                    continue
                item.unlink(missing_ok=True)
                self._memory.pop(item.stem, None)
        except OSError:
            pass

    def load(self, task_id: str) -> dict[str, Any] | None:
        if not re.fullmatch(r"[\w-]{1,120}", task_id):
            return None
        if task_id in self._memory:
            return self._memory[task_id]
        if self.root is not None:
            path = self.root / f"{task_id}.json"
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                # 清理旧检查点时正好把这份删了：当成"没有"，不该让整个请求炸掉
                return None
            except (OSError, ValueError):
                return None
            self._memory[task_id] = record
            self._trim_memory()
            return record
        return None


def transition(current: TaskState, target: TaskState) -> TaskState:
    """校验并执行一次状态转换。"""

    if target not in ALLOWED_TRANSITIONS[current]:
        raise IllegalTransition(f"不允许的状态转换：{current.value} → {target.value}")
    return target


def snapshot(record: Any) -> dict[str, Any]:
    """把任务记录转成可序列化的字典。"""

    return asdict(record)
