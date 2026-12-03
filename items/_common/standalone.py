# -*- coding: utf-8 -*-
"""让每个测试项文件可以单独运行、单独调优。

用法（在仓库根目录）::

    python items/arm/030_estop.py --fake          # 不碰硬件，检查骨架
    python items/arm/030_estop.py --yes           # 真机，自动回答确认框
    python items/arm/030_estop.py --yes --set tail_eps=0.02
    python items/arm/030_estop.py --offline       # 只打印清单，不执行

`ctx` 复用框架的 `ItemContext`，所以判据合并、人工确认、安全回调、跨项产物
与界面里跑完全一致。安全回调由 Ctrl-C / SIGTERM 触发（主线程），
`ctx.sleep` 会抛中止；若测试项卡在 SDK 阻塞调用里，回调仍会先执行。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import signal
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

try:
    from nexform_bench.paths import data_root
    ROOT = data_root()
except Exception:                                # noqa: BLE001 —— 源码布局兜底
    pass

from nexform_bench.runner.context import (  # noqa: E402
    ItemAborted, ItemContext, ItemResult, ItemSkipped,
)
from nexform_bench.runner.manifest import spec_from_module  # noqa: E402

try:
    import yaml
except ImportError:                              # pragma: no cover
    yaml = None


# ═════════════════════════════════════════════════════════════════════════════
#  最小执行器：把 ItemContext 需要的接口补齐
# ═════════════════════════════════════════════════════════════════════════════
class _Executor:
    def __init__(self, *, yes: bool = False, events_path=None):
        self.yes = bool(yes)
        self.artifacts: Dict[str, Any] = {}
        self._stop = threading.Event()
        self._reason = ""
        self._safety: Dict[str, List] = {}
        self._lock = threading.RLock()
        self._events_path = events_path
        self._events_fh = None
        if events_path is not None:
            try:
                self._events_fh = open(events_path, "a", encoding="utf-8")
            except OSError as exc:
                _log("warn", f"events.jsonl 打不开：{exc}")

    # ── 状态 ────────────────────────────────────────────────────────────────
    @property
    def aborted(self) -> bool:
        return self._stop.is_set()

    @property
    def abort_reason(self) -> str:
        return self._reason

    def request_stop(self, reason: str) -> None:
        with self._lock:
            first = not self._stop.is_set()
            if first:
                self._reason = str(reason)
                self._stop.set()
        if first:
            _log("warn", f"收到停止请求：{reason}")
            self._fire_safety(self._reason)

    def _fire_safety(self, reason: str) -> None:
        with self._lock:
            callbacks = [cb for cbs in self._safety.values() for cb in cbs]
        for callback in callbacks:
            try:
                callback(reason)
            except Exception as exc:             # noqa: BLE001
                _log("error", f"安全回调异常：{exc.__class__.__name__}: {exc}")

    # ── ItemContext 需要的接口 ──────────────────────────────────────────────
    def emit(self, event: dict) -> None:
        payload = dict(event)
        payload.setdefault("ts", datetime.now().astimezone()
                           .isoformat(timespec="milliseconds"))
        if self._events_fh is not None:
            with self._lock:
                try:
                    self._events_fh.write(json.dumps(
                        payload, ensure_ascii=False,
                        separators=(",", ":")) + "\n")
                    self._events_fh.flush()
                except (OSError, ValueError):
                    pass
        if event.get("t") == "log":
            _log(str(event.get("level") or "info"),
                 str(event.get("text") or ""), event.get("item"))
        elif event.get("t") == "progress":
            text = str(event.get("text") or "")
            frac = float(event.get("frac") or 0.0)
            _log("info", f"{text}（{frac * 100:.0f}%）", event.get("item"))

    def ask(self, spec, question, *, choices=(), default=None,
            timeout_s: float = 0.0, number=None):
        if number is not None:
            # 读数必须由人给出：`--yes` 也不自动填，非交互终端直接判失败，
            # 避免零重力/千分表项在无人值守时拿默认 0 假通过。
            if not sys.stdin.isatty():
                _log("error", f"人工读数需要交互终端，不能自动取值：{question}",
                     spec.id)
                return None
            unit = str(number.get("unit") or "")
            minimum = number.get("minimum")
            maximum = number.get("maximum")
            hint = f"（{unit}）" if unit else ""
            while True:
                raw = input(f"\n[{spec.id}] {question}{hint} "
                            f"[默认 {default!r}]：").strip()
                if not raw:
                    value = float(default)
                else:
                    try:
                        value = float(raw)
                    except ValueError:
                        _log("warn", f"请输入数字：{raw!r}", spec.id)
                        continue
                if minimum is not None and value < float(minimum):
                    _log("warn", f"读数 {value:g} 小于下限 {float(minimum):g}",
                         spec.id)
                    continue
                if maximum is not None and value > float(maximum):
                    _log("warn", f"读数 {value:g} 大于上限 {float(maximum):g}",
                         spec.id)
                    continue
                _log("info", f"人工读数：{question} → {value:g}", spec.id)
                return value
        if self.yes:
            value = choices[0] if choices else True
            _log("warn", f"自动确认：{question} → {value!r}", spec.id)
            return value
        if not sys.stdin.isatty():
            _log("warn", f"非交互终端，取默认值：{question} → {default!r}", spec.id)
            return default
        if choices:
            print(f"\n[{spec.id}] {question}")
            for index, choice in enumerate(choices, 1):
                print(f"  {index}. {choice}")
            raw = input(f"选择 [默认 {default!r}]：").strip()
            if not raw:
                value = default
            elif raw.isdigit() and 1 <= int(raw) <= len(choices):
                value = choices[int(raw) - 1]
            elif raw in choices:
                value = raw
            else:
                value = default
            _log("info", f"人工确认：{question} → {value!r}", spec.id)
            return value
        raw = input(f"\n[{spec.id}] {question} [Y/n]：").strip().lower()
        value = default if not raw else raw in ("y", "yes", "1", "是")
        _log("info", f"人工确认：{question} → {value!r}", spec.id)
        return value

    def add_safety_callback(self, item_id: str, callback) -> None:
        with self._lock:
            self._safety.setdefault(str(item_id), []).append(callback)
            aborted = self._stop.is_set()
            reason = self._reason
        if aborted:
            try:
                callback(reason)
            except Exception as exc:             # noqa: BLE001
                _log("error", f"安全回调异常：{exc.__class__.__name__}: {exc}")

    def clear_safety_callbacks(self, item_id: str) -> None:
        with self._lock:
            self._safety.pop(str(item_id), None)


_SINK = None
_SINK_LOCK = threading.Lock()


def _log(level: str, text: str, item: str = "") -> None:
    """同时写终端和本次运行的 console.log（如果已打开）。"""
    stamp = datetime.now().strftime("%H:%M:%S")
    prefix = f"[{stamp}] " + (f"[{item}] " if item else "")
    line = f"{prefix}[{level}] {text}"
    with _SINK_LOCK:
        print(line, flush=True)
        if _SINK is not None:
            try:
                _SINK.write(line + "\n")
                _SINK.flush()
            except (OSError, ValueError):
                pass


# ═════════════════════════════════════════════════════════════════════════════
#  入口
# ═════════════════════════════════════════════════════════════════════════════
def _parse_args(argv):
    ap = argparse.ArgumentParser(description="单独运行一个测试项")
    ap.add_argument("--fake", action="store_true",
                    help="不碰硬件：走测试项里的 fake 分支")
    ap.add_argument("--yes", action="store_true",
                    help="自动回答所有人工确认（危险；真机调试用）")
    ap.add_argument("--run-dir", default="",
                    help="运行目录（轨迹/证据），默认 logs/standalone/<时间>_<id>")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                    help="临时覆盖判据，可重复，如 --set tail_eps=0.02")
    ap.add_argument("--info", action="store_true",
                    help="只打印本项说明（清单 + 文档字符串 + 判据），不执行")
    return ap.parse_args(argv)


def _load_module(path: Path):
    name = "_standalone_item"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"无法加载：{path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _coerce(default, raw: str):
    if isinstance(default, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on", "是")
    if isinstance(default, int) and not isinstance(default, bool):
        return int(raw)
    if isinstance(default, float):
        return float(raw)
    return raw


def _criteria(spec, sets) -> dict:
    values = dict(spec.criteria)
    path = ROOT / "config" / "criteria.yaml"
    if yaml is not None and path.is_file():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for key, value in (data.get(spec.id) or {}).items():
            values[str(key)] = value
    for item in sets or []:
        if "=" not in item:
            _log("warn", f"--set 需要 KEY=VALUE：{item!r}")
            continue
        key, raw = item.split("=", 1)
        key = key.strip()
        if key not in values:
            _log("warn", f"--set 未知判据 {key!r}（已忽略；本项判据："
                         + ", ".join(sorted(values)) + "）")
            continue
        try:
            values[key] = _coerce(values[key], raw)
        except (TypeError, ValueError) as exc:
            _log("warn", f"--set {key}={raw!r} 无法转换：{exc}")
    return values


def main(target, argv=None) -> int:
    args = _parse_args(argv)
    path = Path(target).resolve()
    module = _load_module(path)
    spec = spec_from_module(module, path)
    criteria = _criteria(spec, args.set)

    if args.info:
        doc = (module.__doc__ or "").strip()
        print(f"id          : {spec.id}")
        print(f"标题        : {spec.title}")
        print(f"域          : {spec.domain}")
        print(f"说明        : {spec.description or '—'}")
        print(f"脚本        : {path}")
        print(f"资源需求    : {', '.join(spec.requires) or '—'}")
        print(f"超时        : {spec.timeout_s or '默认'}")
        print("判据        :")
        for key, value in sorted(criteria.items()):
            print(f"  {key} = {value}")
        if doc:
            print("\n文档：")
            print(doc)
        return 0

    if args.run_dir:
        run_dir = Path(args.run_dir).expanduser().resolve()
    else:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        run_dir = ROOT / "logs" / "standalone" / f"{stamp}_{spec.id}"
    run_dir.mkdir(parents=True, exist_ok=True)

    global _SINK
    console_path = run_dir / "console.log"
    _SINK = open(console_path, "a", encoding="utf-8")

    executor = _Executor(yes=args.yes,
                         events_path=run_dir / "events.jsonl")
    ctx = ItemContext(spec, executor, fake=args.fake, dry_run=args.fake,
                      criteria=criteria, run_dir=run_dir)

    started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    _log("info", f"运行 {spec.id} · {spec.title}")
    _log("info", f"说明：{spec.description or '—'}")
    _log("info", f"脚本：{path}")
    _log("info", f"模式：{'fake（不碰硬件）' if args.fake else '真实硬件'}"
                 f"{' · 自动确认' if args.yes else ''}")
    _log("info", f"资源需求：{', '.join(spec.requires) or '—'}；"
                 f"超时：{spec.timeout_s or '默认'}")
    if criteria:
        _log("info", "判据：" + ", ".join(
            f"{key}={value}" for key, value in sorted(criteria.items())))
    _log("info", f"运行目录：{run_dir}")
    print()

    def on_signal(signum, _frame):
        executor.request_stop(f"信号 {signum}")

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, on_signal)
        except (ValueError, OSError):
            pass

    box: Dict[str, Any] = {}

    def target_run():
        try:
            value = module.run(ctx)
            if value is None:
                value = ItemResult(True, "")
            elif isinstance(value, bool):
                value = ItemResult(bool(value), "")
            elif isinstance(value, dict):
                value = ItemResult(
                    bool(value.get("passed", value.get("ok", True))),
                    str(value.get("detail") or ""),
                    dict(value.get("data") or {}))
            box["result"] = value
        except ItemSkipped as exc:
            box["result"] = ItemResult(True, str(exc) or "跳过", skipped=True)
        except ItemAborted as exc:
            box["result"] = ItemResult(False, f"中止：{exc}")
            box["aborted"] = True
        except BaseException as exc:             # noqa: BLE001
            import traceback
            box["result"] = ItemResult(
                False, f"{exc.__class__.__name__}: {exc}")
            box["traceback"] = traceback.format_exc()

    started = time.monotonic()
    worker = threading.Thread(target=target_run, name=f"item-{spec.id}",
                              daemon=True)
    worker.start()
    abort_deadline = None
    while worker.is_alive():
        worker.join(0.05)
        if executor.aborted:
            if abort_deadline is None:
                abort_deadline = time.monotonic() + 5.0
            if time.monotonic() >= abort_deadline:
                print("\n中止后测试项仍未退出，强制结束进程（安全回调已执行）。")
                return 3
    duration = time.monotonic() - started

    result = box.get("result") or ItemResult(False, "测试项没有返回结果")
    status = ("skip" if result.skipped else ("pass" if result.passed else "fail"))
    if box.get("aborted"):
        status = "aborted"
    if box.get("traceback"):
        print("\n" + str(box["traceback"]).rstrip())

    ended_at = datetime.now().astimezone().isoformat(timespec="seconds")
    _log("info", f"结果：{status.upper()} · {result.detail or '—'} · {duration:.2f}s")
    if result.data:
        _log("info", "数据：" + json.dumps(result.data, ensure_ascii=False))
    record = {
        "schema": "nexform.bench.standalone.v1",
        "item": spec.id,
        "title": spec.title,
        "domain": spec.domain,
        "description": spec.description,
        "script": str(path),
        "mode": "fake" if args.fake else "real",
        "auto_confirm": bool(args.yes),
        "started_at": started_at,
        "ended_at": ended_at,
        "duration_s": round(duration, 3),
        "result": status,
        "detail": result.detail,
        "data": result.data,
        "criteria": criteria,
        "run_dir": str(run_dir),
    }
    try:
        (run_dir / "result.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
    except OSError as exc:
        _log("warn", f"result.json 写入失败：{exc}")
    _log("info", f"日志：{console_path}")
    _log("info", f"记录：{run_dir / 'result.json'}")
    with _SINK_LOCK:
        if _SINK is not None:
            try:
                _SINK.close()
            except OSError:
                pass
            _SINK = None

    if status in ("pass", "skip"):
        return 0
    if status == "aborted":
        return 3
    return 1
