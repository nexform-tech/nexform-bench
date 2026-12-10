# -*- coding: utf-8 -*-
"""运行器子进程入口：

    python -m nexform_bench.runner.child \
        --run-id 20261128-120000-ab12 \
        --log-dir logs/2026-11-28/20261128-120000-ab12 \
        --items-dir items --items-dir items_local \
        --items arm.home,arm.estop

stdout 只走 JSONL 协议；测试项的 print 被改道到 stderr（上位机收进 console.log）。
"""
from __future__ import annotations

import argparse
import json
import os

import signal
import sys
import threading
import traceback
from pathlib import Path

from ..lifecycle import build_hooks
from .discover import discover
from .execute import Executor
from .protocol import ProtocolWriter, now_iso, split_protocol_stream


def _parse_args(argv=None):
    ap = argparse.ArgumentParser(description="NexForm Bench 测试项运行器")
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--log-dir", required=True)
    ap.add_argument("--items-dir", action="append", default=[])
    ap.add_argument("--items", default="", help="逗号分隔的测试项 id（按顺序）")
    ap.add_argument("--criteria-file", default="")
    ap.add_argument("--fake", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--default-timeout", type=float, default=600.0)
    return ap.parse_args(argv)


def _read_yaml(path) -> dict:
    if not path:
        return {}
    try:
        import yaml
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return data if isinstance(data, dict) else {}
    except Exception:                            # noqa: BLE001 —— 元数据缺了不挡运行
        return {}


def _write_run_meta(path: Path, run_id: str, args, discovery, ids, criteria) -> None:
    """把这次运行的环境完整写下来：清单、判据、硬件配置、Python/平台。"""
    import platform

    from .. import __version__

    from ..paths import data_root

    root = data_root()
    # 上位机可能传一份合并了界面速度/负载的运行专用配置（NEXFORM_BENCH_HW_CONFIG）。
    hw_override = os.environ.get("NEXFORM_BENCH_HW_CONFIG", "").strip()
    meta = {
        "schema": "nexform.bench.run_meta.v1",
        "run_id": run_id,
        "started_at": now_iso(),
        "software_version": __version__,
        "argv": list(sys.argv),
        "cwd": os.getcwd(),
        "python": sys.version,
        "executable": sys.executable,
        "platform": platform.platform(),
        "fake": bool(args.fake),
        "dry_run": bool(args.dry_run),
        "items": [discovery.specs[i].to_dict()
                  for i in ids if i in discovery.specs],
        "criteria_overrides": criteria,
        "hardware_config": _read_yaml(
            hw_override or (root / "config" / "hardware.yaml")),
        "criteria_file": str(args.criteria_file or ""),
        "criteria_file_content": _read_yaml(args.criteria_file),
        "sdk_paths_env": os.environ.get("NEXFORM_BENCH_SDK_PATHS", ""),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _load_criteria(path: str) -> dict:
    if not path:
        return {}
    import yaml

    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"判据覆盖文件不是映射：{path}")
    out = {}
    for item_id, values in data.items():
        if isinstance(values, dict):
            out[str(item_id)] = dict(values)
    return out


class _ControlReader(threading.Thread):
    """读上位机控制命令：answer / stop / estop。"""

    def __init__(self, executor: Executor):
        super().__init__(name="bench-control", daemon=True)
        self.executor = executor
        self._stop = threading.Event()

    def run(self) -> None:
        try:
            for line in sys.stdin:
                if self._stop.is_set():
                    return
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                kind = msg.get("t")
                if kind == "answer":
                    self.executor.answer(str(msg.get("ask_id") or ""),
                                         msg.get("value"))
                elif kind == "estop":
                    self.executor.request_estop()
                elif kind == "stop":
                    self.executor.request_stop("操作员停止")
        except (OSError, ValueError):
            return

    def close(self) -> None:
        self._stop.set()


def main(argv=None) -> int:
    args = _parse_args(argv)
    run_id = str(args.run_id)
    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "items").mkdir(parents=True, exist_ok=True)

    # 先把 fd 1 让给协议，再让任何人的 print 走 stderr。
    protocol = split_protocol_stream()
    writer = ProtocolWriter(
        protocol,
        events_path=log_dir / "events.jsonl",
        run_id=run_id,
        item_logs_dir=log_dir / "items",
    )

    try:
        dirs = [Path(p).resolve() for p in (args.items_dir or [])]
        # 测试项目录常驻 sys.path：测试项可以在 run() 里再 import 同目录/共享包。
        for directory in dirs:
            if str(directory) not in sys.path:
                sys.path.insert(0, str(directory))
        discovery = discover(dirs)
        for err in discovery.errors:
            writer.emit({"t": "log", "level": "error",
                         "text": f"测试项清单错误：{err.get('path')}：{err.get('error')}",
                         "script": err.get("path")})
        for shadow in discovery.shadows:
            writer.emit({"t": "log", "level": "warn",
                         "text": (f"测试项 {shadow['id']} 被覆盖："
                                  f"{shadow['overridden_from']} → "
                                  f"{shadow['overridden_by']}")})

        ids = [x.strip() for x in str(args.items or "").split(",") if x.strip()]
        if not ids:
            writer.emit({"t": "fatal", "message": "没有指定要执行的测试项"})
            return 2

        criteria = _load_criteria(args.criteria_file)
        try:
            meta_path = log_dir / "run_meta.json"
            _write_run_meta(meta_path, run_id, args, discovery, ids, criteria)
            writer.emit({"t": "log", "level": "info",
                         "text": f"运行元数据：{meta_path}"})
        except Exception as exc:                 # noqa: BLE001
            writer.emit({"t": "log", "level": "warn",
                         "text": f"运行元数据写入失败：{exc}"})
        pre_run, post_run = build_hooks(
            fake=args.fake, dry_run=args.dry_run)
        executor = Executor(
            discovery.specs, ids, writer.emit,
            fake=args.fake, dry_run=args.dry_run,
            default_timeout_s=args.default_timeout,
            criteria_overrides=criteria,
            run_dir=log_dir,
            pre_run=pre_run, post_run=post_run,
        )
        control = _ControlReader(executor)
        control.start()

        def _on_signal(signum, _frame):
            writer.emit({"t": "log", "level": "warn",
                         "text": f"收到信号 {signum}，执行安全停止"})
            executor.request_estop()

        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, _on_signal)
            except (ValueError, OSError):
                pass

        outcome = executor.run()
        control.close()
        return 3 if outcome.get("aborted") else 0
    except BaseException as exc:                 # noqa: BLE001 —— 最后一道兜底
        writer.emit({"t": "fatal", "message": f"{exc.__class__.__name__}: {exc}",
                     "traceback": traceback.format_exc()})
        return 1
    finally:
        writer.close()
        try:
            protocol.flush()
            protocol.close()
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
