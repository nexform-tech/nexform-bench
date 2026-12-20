# -*- coding: utf-8 -*-
"""执行器：按操作员给定的顺序跑测试项，隔离单项失败。

隔离边界：

- 单项抛异常 → 该项 `fail`，继续下一项；
- 单项超时 / 操作员停止 / 急停 → 立即触发安全回调，**整轮中止**（不继续跑）；
- 执行器本身不碰任何硬件，安全动作由测试项通过 `ctx.on_safety_stop` 注册。
"""
from __future__ import annotations

import json
import os
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from .context import ItemAborted, ItemContext, ItemResult, ItemSkipped
from .discover import load_module
from .manifest import ItemSpec
from .protocol import now_iso

PASS, FAIL, SKIP, ABORTED = "pass", "fail", "skip", "aborted"


class Executor:
    def __init__(self, specs: Dict[str, ItemSpec], ids: Sequence[str],
                 emit: Callable[[dict], None], *,
                 fake: bool = False, dry_run: bool = False,
                 default_timeout_s: float = 600.0,
                 criteria_overrides: Optional[Dict[str, dict]] = None,
                 run_dir=None,
                 pre_run: Optional[Callable[[Callable[[dict], None]], dict]] = None,
                 post_run: Optional[Callable[[Callable[[dict], None]], dict]] = None):
        self.specs = dict(specs)
        self.ids = [str(x) for x in ids]
        self._emit = emit
        self.fake = bool(fake)
        self.dry_run = bool(dry_run)
        self.default_timeout_s = float(default_timeout_s)
        self.criteria_overrides = dict(criteria_overrides or {})
        self.run_dir = Path(run_dir) if run_dir else None
        #: 运行前后置（激活 / 擦除授权）。返回 dict: {"ok", "detail", ...}
        self.pre_run = pre_run
        self.post_run = post_run

        self.artifacts: Dict[str, Any] = {}

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._abort_reason = ""
        self._asks: Dict[str, dict] = {}
        self._ask_seq = 0
        self._safety: Dict[str, List[Callable[[str], None]]] = {}
        self._current_index = 0
        self._current_item = ""

    # ── 状态 ────────────────────────────────────────────────────────────────
    @property
    def aborted(self) -> bool:
        return self._stop.is_set()

    @property
    def abort_reason(self) -> str:
        return self._abort_reason

    def emit(self, event: dict) -> None:
        payload = dict(event)
        if self._current_item and "item" not in payload:
            payload["item"] = self._current_item
        if "index" not in payload and "t" not in ("run_start", "run_end"):
            payload["index"] = self._current_index
        try:
            self._emit(payload)
        except Exception:                        # noqa: BLE001 —— 出口绝不能拖垮运行
            pass

    # ── 停止 / 急停 ─────────────────────────────────────────────────────────
    def request_stop(self, reason: str = "操作员停止") -> None:
        with self._lock:
            first = not self._stop.is_set()
            if first:
                self._abort_reason = str(reason)
                self._stop.set()
        if first:
            self.emit({"t": "log", "level": "warn",
                       "text": f"收到停止请求：{reason}"})
            self._fire_safety(self._abort_reason)
        self._wake_all_asks()

    def request_estop(self) -> None:
        self.request_stop("急停")

    def add_safety_callback(self, item_id: str,
                            callback: Callable[[str], None]) -> None:
        """注册安全回调。若此刻已停止/急停，立刻补调一次。

        防止「按下急停」与「测试项刚注册回调」之间的竞态：晚注册的回调也会
        拿到停止原因。回调可能被调用多次，必须幂等。
        """
        reason = ""
        with self._lock:
            self._safety.setdefault(str(item_id), []).append(callback)
            if self._stop.is_set():
                reason = self._abort_reason or "已停止"
        if reason:
            try:
                callback(reason)
            except Exception as exc:             # noqa: BLE001
                self.emit({"t": "log", "level": "error",
                           "text": f"安全回调异常：{exc.__class__.__name__}: {exc}"})

    def _fire_safety(self, reason: str) -> None:
        with self._lock:
            callbacks = [cb for cbs in self._safety.values() for cb in cbs]
        for cb in callbacks:
            try:
                cb(reason)
            except Exception as exc:             # noqa: BLE001
                self.emit({"t": "log", "level": "error",
                           "text": f"安全回调异常：{exc.__class__.__name__}: {exc}"})

    def _clear_safety(self, item_id: str) -> None:
        with self._lock:
            self._safety.pop(str(item_id), None)

    def clear_safety_callbacks(self, item_id: str) -> None:
        """测试项关闭硬件会话前注销自己的安全回调。"""
        self._clear_safety(item_id)

    # ── 人工问答 ────────────────────────────────────────────────────────────
    def ask(self, spec: ItemSpec, question: str, *, choices: Sequence[str] = (),
            default: Any = None, timeout_s: float = 0.0,
            kind: str = "", minimum: Optional[float] = None,
            maximum: Optional[float] = None,
            decimals: Optional[int] = None,
            image: Optional[str] = None) -> Any:
        if self.aborted:
            raise ItemAborted(self._abort_reason or "已停止")
        kind = str(kind or ("choice" if choices else "confirm"))
        auto = os.environ.get("NEXFORM_BENCH_AUTO_CONFIRM", "").strip().lower()
        if auto:
            # 仅测试用：1/yes/true = 一律同意（选择题取第一项）；其它值 = 取默认。
            if auto in ("1", "yes", "true", "on"):
                value = choices[0] if choices else (
                    default if kind == "number" else True)
            else:
                value = default
            self.emit({"t": "log", "level": "warn",
                       "item": spec.id, "script": spec.path,
                       "text": f"[测试模式] 自动确认：{question} → {value!r}"})
            return value
        with self._lock:
            self._ask_seq += 1
            ask_id = f"ask-{self._ask_seq}"
            event = threading.Event()
            entry = {"event": event, "value": default, "answered": False}
            self._asks[ask_id] = entry
        payload = {
            "t": "ask", "item": spec.id, "script": spec.path,
            "ask_id": ask_id, "question": str(question),
            "choices": [str(x) for x in choices],
            "default": default,
            "kind": kind,
        }
        if kind == "number":
            payload.update({"minimum": minimum, "maximum": maximum,
                            "decimals": decimals})
        if image:
            payload["image"] = str(image)
        self.emit(payload)
        waited = event.wait(timeout_s if timeout_s > 0 else None)
        with self._lock:
            self._asks.pop(ask_id, None)
            answered = entry["answered"]
            value = entry["value"]
        if self.aborted:
            raise ItemAborted(self._abort_reason or "已停止")
        if not waited and not answered:
            if kind == "number":
                self.emit({"t": "log", "level": "warn",
                           "text": f"数值输入超时（{timeout_s:g}s），按取消处理"})
                return None
            self.emit({"t": "log", "level": "warn",
                       "text": f"人工确认超时（{timeout_s:g}s），取默认值 {default!r}"})
            return default
        self.emit({"t": "log", "level": "info",
                   "text": f"人工确认：{question} → {value!r}"})
        return value

    def answer(self, ask_id: str, value: Any) -> bool:
        with self._lock:
            entry = self._asks.get(str(ask_id))
            if entry is None:
                return False
            entry["value"] = value
            entry["answered"] = True
        entry["event"].set()
        return True

    def _wake_all_asks(self) -> None:
        with self._lock:
            entries = list(self._asks.values())
        for entry in entries:
            entry["event"].set()

    # ── 主流程 ──────────────────────────────────────────────────────────────
    def run(self) -> dict:
        started_at = now_iso()
        t0 = time.monotonic()
        plan = [self.specs[i] for i in self.ids if i in self.specs]
        missing = [i for i in self.ids if i not in self.specs]
        for item_id in missing:
            self.emit({"t": "log", "level": "error",
                       "text": f"找不到测试项：{item_id}（已跳过）"})
        self.emit({"t": "run_start", "started_at": started_at,
                   "items": [{"id": s.id, "title": s.title,
                              "script": s.path, "index": n}
                             for n, s in enumerate(plan)]})

        results: List[dict] = []
        overall_ok = not missing
        hard_abort = False

        # ── 前置：激活授权（不碰测试项）──────────────────────────────────
        self._current_item = ""
        self._current_index = -1
        pre: Optional[dict] = None
        if self.pre_run is not None and not self.dry_run:
            self.emit({"t": "run_pre_start", "phase": "activation"})
            try:
                pre = dict(self.pre_run(self.emit))
            except BaseException as exc:         # noqa: BLE001 —— 前置失败必须收口
                pre = {"ok": False,
                       "detail": f"{exc.__class__.__name__}: {exc}"}
            self.emit({"t": "run_pre_end", **(pre or {})})
            if not pre.get("ok"):
                hard_abort = True
                overall_ok = False
                self._abort_reason = (
                    f"前置激活失败：{pre.get('detail') or '未知错误'}")
                self.emit({"t": "log", "level": "error",
                           "text": self._abort_reason})

        for index, spec in enumerate(plan):
            self._current_index = index
            self._current_item = spec.id
            if hard_abort or self.aborted:
                results.append({
                    "id": spec.id, "title": spec.title, "script": spec.path,
                    "status": ABORTED,
                    "detail": self._abort_reason or "运行已中止",
                    "duration_s": 0.0, "data": {}, "index": index,
                })
                self.emit({"t": "item_end", "item": spec.id,
                           "script": spec.path, "index": index,
                           "status": ABORTED,
                           "detail": self._abort_reason or "运行已中止",
                           "duration_s": 0.0, "data": {}})
                overall_ok = False
                continue
            result, aborted_run = self._run_one(spec, index)
            results.append({
                "id": spec.id, "title": spec.title, "script": spec.path,
                "status": result["status"], "detail": result["detail"],
                "duration_s": result["duration_s"],
                "data": result["data"], "index": index,
            })
            if result["status"] not in (PASS, SKIP):
                overall_ok = False
            if aborted_run:
                hard_abort = True

        # ── 后置：擦除授权（停止/急停也执行；前置失败则跳过）────────────
        self._current_item = ""
        self._current_index = -1
        post: Optional[dict] = None
        if (self.post_run is not None and not self.dry_run
                and (pre is None or pre.get("ok"))):
            self.emit({"t": "run_post_start", "phase": "erase_license"})
            try:
                post = dict(self.post_run(self.emit))
            except BaseException as exc:         # noqa: BLE001
                post = {"ok": False,
                        "detail": f"{exc.__class__.__name__}: {exc}"}
            self.emit({"t": "run_post_end", **(post or {})})
            if not post.get("ok"):
                overall_ok = False
                self.emit({"t": "log", "level": "error",
                           "text": "收尾擦除失败："
                                   + str(post.get("detail") or "未知错误")})

        ended_at = now_iso()
        outcome = {
            "ok": bool(overall_ok and not self.aborted),
            "aborted": bool(self.aborted or hard_abort),
            "started_at": started_at,
            "ended_at": ended_at,
            "duration_s": round(time.monotonic() - t0, 2),
            "items": results,
            "abort_reason": self._abort_reason,
            "pre": pre,
            "post": post,
        }
        self.emit({"t": "run_end", **outcome})
        self._clear_safety("")
        return outcome

    def _run_one(self, spec: ItemSpec, index: int) -> tuple[dict, bool]:
        self.emit({"t": "item_start", "item": spec.id, "title": spec.title,
                   "script": spec.path, "index": index,
                   "started_at": now_iso()})
        effective = self._effective_criteria(spec)
        self.emit({"t": "log", "item": spec.id, "script": spec.path,
                   "index": index, "level": "info",
                   "text": "清单：" + json.dumps(
                       spec.to_dict(), ensure_ascii=False,
                       separators=(",", ":"))})
        self.emit({"t": "log", "item": spec.id, "script": spec.path,
                   "index": index, "level": "info",
                   "text": "生效判据：" + json.dumps(
                       effective, ensure_ascii=False,
                       separators=(",", ":"))})
        started = time.monotonic()
        box: Dict[str, Any] = {}
        ctx = ItemContext(
            spec, self, fake=self.fake, dry_run=self.dry_run,
            criteria=self._effective_criteria(spec), run_dir=self.run_dir)

        def target() -> None:
            try:
                extra = [spec.source] if spec.source else []
                module = load_module(spec.path, extra_paths=extra)
                run_fn = getattr(module, "run", None)
                if not callable(run_fn):
                    raise RuntimeError("测试项文件缺少 run(ctx)")
                value = run_fn(ctx)
                if value is None:
                    value = ItemResult(True, "")
                if isinstance(value, ItemResult):
                    box["result"] = value
                elif isinstance(value, bool):
                    box["result"] = ItemResult(bool(value), "")
                elif isinstance(value, dict):
                    box["result"] = ItemResult(
                        bool(value.get("passed", value.get("ok", True))),
                        str(value.get("detail") or ""),
                        dict(value.get("data") or {}))
                else:
                    raise TypeError(
                        f"run(ctx) 返回类型不支持：{type(value).__name__}")
            except ItemSkipped as exc:
                box["result"] = ItemResult(True, str(exc) or "跳过", skipped=True)
            except ItemAborted as exc:
                box["result"] = ItemResult(False, f"中止：{exc}")
                box["aborted"] = True
            except BaseException as exc:         # noqa: BLE001 —— 单项失败不外溢
                box["result"] = ItemResult(
                    False, f"{exc.__class__.__name__}: {exc}")
                box["traceback"] = traceback.format_exc()

        timeout_s = float(spec.timeout_s or self.default_timeout_s)
        thread = threading.Thread(target=target, name=f"item-{spec.id}",
                                  daemon=True)
        thread.start()
        thread.join(timeout_s)

        timed_out = thread.is_alive()
        if timed_out:
            self.request_stop(f"测试项超时（>{timeout_s:g}s）")
            result = ItemResult(False, f"超时（>{timeout_s:g}s），已触发安全停止")
            status = FAIL
            hard_abort = True
        else:
            result = box.get("result") or ItemResult(False, "测试项没有返回结果")
            status = SKIP if result.skipped else (PASS if result.passed else FAIL)
            hard_abort = bool(box.get("aborted"))

        if box.get("traceback"):
            self.emit({"t": "log", "item": spec.id, "script": spec.path,
                       "index": index, "level": "error",
                       "text": "测试项异常：\n" + str(box["traceback"]).strip()})

        self._clear_safety(spec.id)
        duration = round(time.monotonic() - started, 3)
        payload = {
            "t": "item_end", "item": spec.id, "title": spec.title,
            "script": spec.path, "index": index, "status": status,
            "detail": result.detail, "duration_s": duration,
            "data": result.data,
        }
        self.emit(payload)
        return {"status": status, "detail": result.detail,
                "duration_s": duration, "data": result.data}, hard_abort

    def _effective_criteria(self, spec: ItemSpec) -> Dict[str, Any]:
        merged = dict(spec.criteria)
        for key, value in (self.criteria_overrides.get(spec.id) or {}).items():
            merged[str(key)] = value
        return merged
