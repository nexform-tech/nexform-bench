# -*- coding: utf-8 -*-
"""测试项唯一入口 `ctx`。

约定（写进测试项模板）：

- 不准 import PyQt5，不准直接 print 给界面看；一切走 ctx。
- 不准在文件顶层碰硬件（发现阶段会导入文件）。
- 收尾不准失能/急停；整轮结束由框架的收尾项负责。
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence

from .manifest import ItemSpec


class ItemAborted(RuntimeError):
    """操作员停止 / 急停 / 运行超时：测试项应立刻放手退出。"""


class ItemSkipped(RuntimeError):
    """前置条件不满足，本项跳过（不算失败）。"""


@dataclass
class ItemResult:
    passed: bool
    detail: str = ""
    data: Dict[str, Any] = field(default_factory=dict)
    skipped: bool = False


class ItemContext:
    """传给 `run(ctx)` 的对象。"""

    def __init__(self, spec: ItemSpec, executor, *,
                 fake: bool = False, dry_run: bool = False,
                 criteria: Optional[Dict[str, Any]] = None,
                 run_dir=None):
        self._spec = spec
        self._ex = executor
        self.fake = bool(fake)
        self.dry_run = bool(dry_run)
        self._criteria = dict(criteria or {})
        #: 本次运行的目录；测试项可在这里写轨迹/证据文件（可能为 None）。
        self.run_dir = Path(run_dir) if run_dir else None

    # ── 身份 ────────────────────────────────────────────────────────────────
    @property
    def item_id(self) -> str:
        return self._spec.id

    @property
    def title(self) -> str:
        return self._spec.title

    @property
    def script(self) -> str:
        return self._spec.path

    # ── 日志 / 进度 ─────────────────────────────────────────────────────────
    def log(self, text: str, level: str = "info") -> None:
        self._ex.emit({"t": "log", "item": self.item_id,
                       "script": self._spec.path,
                       "level": str(level or "info"), "text": str(text)})

    def info(self, text: str) -> None:
        self.log(text, "info")

    def ok(self, text: str) -> None:
        self.log(text, "ok")

    def warn(self, text: str) -> None:
        self.log(text, "warn")

    def error(self, text: str) -> None:
        self.log(text, "error")

    def progress(self, fraction: float, text: str = "") -> None:
        try:
            frac = max(0.0, min(1.0, float(fraction)))
        except (TypeError, ValueError):
            frac = 0.0
        self._ex.emit({"t": "progress", "item": self.item_id,
                       "script": self._spec.path,
                       "frac": round(frac, 4), "text": str(text)})

    def emit_event(self, kind: str, **fields) -> None:
        """发一条结构化事件（例如硬件状态快照）。

        事件同时进入上位机协议流、`events.jsonl` 与单项日志；字段由调用方约定。
        测试项仍然**不准** import PyQt5 —— 这里只产生数据，渲染在上位机。
        """
        payload = {"t": str(kind), "item": self.item_id,
                   "script": self._spec.path}
        payload.update(fields)
        self._ex.emit(payload)

    # ── 人工交互 ────────────────────────────────────────────────────────────
    def ask(self, question: str, *, choices: Sequence[str] = (),
            default: Any = None, timeout_s: float = 0.0,
            kind: str = "", **extra: Any) -> Any:
        """向操作员提问。`choices` 为空时返回 bool（是/否）。

        测试项线程在这里等待；急停/停止时抛 `ItemAborted`，不会卡住整轮。
        """
        return self._ex.ask(
            self._spec, str(question), choices=tuple(choices),
            default=default, timeout_s=float(timeout_s),
            kind=str(kind or ""), **extra)

    def ask_number(self, question: str, *, default: float = 0.0,
                   minimum: float = -1e9, maximum: float = 1e9,
                   decimals: int = 3,
                   timeout_s: float = 0.0) -> Optional[float]:
        """向操作员要一个数值（如千分表读数）。

        取消或超时返回 `None`，由测试项决定是重问还是判失败；绝不把"没读到"
        静默记成 0。真正的停止/急停仍抛 `ItemAborted`（由 executor 负责）。
        """
        value = self._ex.ask(
            self._spec, str(question), choices=(),
            default=float(default), timeout_s=float(timeout_s),
            kind="number", minimum=float(minimum), maximum=float(maximum),
            decimals=int(decimals))
        if value is None:
            return None
        number = float(value)
        if not (math.isfinite(number) and minimum <= number <= maximum):
            raise ValueError(f"数值超出范围 [{minimum:g}, {maximum:g}]：{number!r}")
        return number

    def confirm(self, question: str, default: bool = False, *,
                timeout_s: float = 0.0) -> bool:
        return bool(self.ask(question, default=default, timeout_s=timeout_s))

    def choose(self, question: str, choices: Sequence[str],
               default: Optional[str] = None, **extra: Any) -> str:
        return str(self.ask(question, choices=choices, default=default,
                            **extra))

    def verdict(self, question: str = "本项是否通过？") -> str:
        return self.choose(question, ["通过", "不通过"], default="通过")

    # ── 判据 / 跨项产物 ─────────────────────────────────────────────────────
    def criteria(self, name: str, default: Any = None) -> Any:
        return self._criteria.get(str(name), default)

    def put(self, key: str, value: Any) -> None:
        self._ex.artifacts[str(key)] = value

    def get(self, key: str, default: Any = None) -> Any:
        return self._ex.artifacts.get(str(key), default)

    # ── 安全 ────────────────────────────────────────────────────────────────
    def on_safety_stop(self, callback: Callable[[str], None]) -> None:
        """注册急停回调：操作员按急停/停止时由框架**立即**在控制线程调用。

        回调可能被调用多次（停止时 + 晚注册补调），必须幂等。
        """
        self._ex.add_safety_callback(self._spec.id, callback)

    def clear_safety_stop(self) -> None:
        """注销本项的安全回调（关闭硬件会话前调用，避免停已关闭的设备）。"""
        self._ex.clear_safety_callbacks(self._spec.id)

    def sleep(self, seconds: float) -> None:
        """可中断的等待；停止/急停时抛 `ItemAborted`。"""
        end = time.monotonic() + max(0.0, float(seconds))
        while True:
            self.check_abort()
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(0.05, left))

    def check_abort(self) -> None:
        if self._ex.aborted:
            raise ItemAborted(self._ex.abort_reason or "已停止")

    # ── 结果 ────────────────────────────────────────────────────────────────
    def pass_(self, detail: str = "", data: Optional[dict] = None) -> ItemResult:
        return ItemResult(True, str(detail), dict(data or {}))

    def fail(self, detail: str, data: Optional[dict] = None) -> ItemResult:
        return ItemResult(False, str(detail), dict(data or {}))

    def skip(self, reason: str = "") -> ItemResult:
        raise ItemSkipped(str(reason) or "跳过")
