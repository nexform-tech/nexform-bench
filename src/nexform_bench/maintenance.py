# -*- coding: utf-8 -*-
"""一次性维护动作：清除错误 / 复位。

界面按钮和命令行都用它。**不经过测试项运行器**：连一次 STM32、执行、读状态、断开。
运行测试期间界面按钮是灰的，不会和子进程抢串口。

命令行::

    python -m nexform_bench.maintenance --action reset
    python -m nexform_bench.maintenance --action clear_faults
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
HW_CONFIG = ROOT / "config" / "hardware.yaml"

ACTIONS = {
    "clear_faults": "清除错误",
    "reset": "复位",
}


def _hardware() -> dict:
    try:
        with open(HW_CONFIG, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _ensure_sdk_paths() -> None:
    env = os.environ.get("NEXFORM_BENCH_SDK_PATHS", "")
    entries = [p for p in env.split(os.pathsep) if p.strip()]
    entries += list(_hardware().get("sdk_paths") or [])
    for entry in entries:
        path = Path(str(entry)).expanduser()
        if not path.is_absolute():
            path = ROOT / path
        if path.is_dir() and str(path) not in sys.path:
            sys.path.insert(0, str(path))


def configured_port() -> str:
    arm = _hardware().get("arm") or {}
    text = str(arm.get("port") or "").strip()
    return text if text and Path(text).exists() else ""


def run_action(action: str, port: str = "") -> dict:
    """执行一次维护动作并返回状态。异常原样抛出，由调用方展示。"""
    name = str(action or "").strip()
    if name not in ACTIONS:
        raise ValueError(f"不支持的维护动作：{action!r}（可用 {list(ACTIONS)}）")
    _ensure_sdk_paths()
    try:
        import litearm
    except ImportError as exc:
        raise RuntimeError(
            "未安装 litearm-python；装进运行环境或在 "
            "config/hardware.yaml 的 sdk_paths 指向源码") from exc

    resolved = (str(port or "").strip()
                or configured_port()
                or (litearm.find_cdc_port() or ""))
    if not resolved:
        raise RuntimeError(
            "未找到 STM32 CDC（1d50:606f）：检查 USB 线/供电，"
            "或在 config/hardware.yaml 的 arm.port 指定串口")

    arm = litearm.Arm(port=resolved).connect()
    try:
        getattr(arm, name)()
        state = arm.get_status_now(timeout=1.5).value
    finally:
        try:
            arm.close()
        except Exception:                        # noqa: BLE001
            pass
    return {
        "action": name,
        "label": ACTIONS[name],
        "port": resolved,
        "mode": int(state.mode) if state is not None else None,
        "mode_name": str(state.mode_name) if state is not None else "",
        "enabled": bool(state.enabled) if state is not None else False,
        "faulted": bool(state.faulted) if state is not None else None,
        "sdk": str(getattr(litearm, "__file__", "")),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="NexForm Bench 维护动作")
    ap.add_argument("--action", required=True, choices=sorted(ACTIONS))
    ap.add_argument("--port", default="", help="STM32 串口（默认自动探测）")
    args = ap.parse_args(argv)
    try:
        info = run_action(args.action, args.port)
    except Exception as exc:                     # noqa: BLE001
        print(f"失败：{exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
