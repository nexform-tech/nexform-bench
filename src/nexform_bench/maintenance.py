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

from .paths import data_root

ROOT = data_root()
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


def ensure_sdk_paths() -> None:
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


def _import_arm_sdk():
    ensure_sdk_paths()
    try:
        import litearm
    except ImportError as exc:
        raise RuntimeError(
            "未安装 litearm-python；装进运行环境或在 "
            "config/hardware.yaml 的 sdk_paths 指向源码") from exc
    return litearm


def _resolve_port(litearm, port: str = "") -> str:
    resolved = (str(port or "").strip()
                or configured_port()
                or (litearm.find_cdc_port() or ""))
    if not resolved:
        raise RuntimeError(
            "未找到 STM32 CDC（1d50:606f）：检查 USB 线/供电，"
            "或在 config/hardware.yaml 的 arm.port 指定串口")
    return resolved


def _fault_detail_payload(arm) -> dict:
    getter = getattr(arm, "get_fault_detail", None)
    if not callable(getter):
        return {}
    try:
        detail = getter(timeout=0.6)
    except TypeError:
        detail = getter()
    return {
        "fault_tick": int(getattr(detail, "fault_tick", 0) or 0),
        "fault_cause": int(getattr(detail, "fault_cause", 0) or 0),
        "fault_reason": [int(x) for x in
                         (getattr(detail, "fault_reason", None) or [])],
        "drop_hold_reason": int(getattr(detail, "drop_hold_reason", 0) or 0),
    }


def _state_payload(arm, state, port: str) -> dict:
    """`RobotState` -> 故障页事件（字段与子进程的 `arm_state` 一致）。"""
    if state is None:
        return {}
    joint_fault = int(getattr(state, "joint_fault", 0) or 0)
    fields = {
        "t": "arm_state",
        "online": True,
        "port": str(port or ""),
        "n": int(getattr(state, "n", 0) or 0),
        "mode": int(getattr(state, "mode", 0) or 0),
        "mode_name": str(getattr(state, "mode_name", "") or ""),
        "enabled": bool(getattr(state, "enabled", False)),
        "flags": int(getattr(state, "flags", 0) or 0),
        "flag_names": [str(x) for x in
                       (getattr(state, "flag_names", None) or [])],
        "joint_fault": joint_fault,
        "fault_axes": [i for i in range(16) if joint_fault & (1 << i)],
        "fault_reason": [int(x) for x in
                         (getattr(state, "fault_reason", None) or [])],
        "drop_hold_reason": int(getattr(state, "drop_hold_reason", 0) or 0),
        "fault_detail_available": bool(
            getattr(state, "fault_detail_available", False)),
        "has_fault_detail": False,
    }
    if joint_fault and fields["fault_detail_available"]:
        try:
            detail = _fault_detail_payload(arm)
        except Exception:                        # noqa: BLE001 —— 原因可降级
            detail = {}
        if detail:
            fields["has_fault_detail"] = True
            fields["detail"] = detail
            if detail.get("fault_reason"):
                fields["fault_reason"] = detail["fault_reason"]
            if detail.get("drop_hold_reason"):
                fields["drop_hold_reason"] = detail["drop_hold_reason"]
    return fields


def run_action(action: str, port: str = "") -> dict:
    """执行一次维护动作并返回状态。异常原样抛出，由调用方展示。"""
    name = str(action or "").strip()
    if name not in ACTIONS:
        raise ValueError(f"不支持的维护动作：{action!r}（可用 {list(ACTIONS)}）")
    litearm = _import_arm_sdk()
    resolved = _resolve_port(litearm, port)

    fault: dict = {}
    arm = litearm.Arm(port=resolved).connect()
    try:
        getattr(arm, name)()
        state = arm.get_status_now(timeout=1.5).value
        fault = _state_payload(arm, state, resolved)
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
        "fault": fault,
        "sdk": str(getattr(litearm, "__file__", "")),
    }


def read_snapshot(port: str = "") -> dict:
    """空闲时只读地连一次机械臂，返回故障页事件（不使能、不动作）。

    运行期间不能用：设备被子进程持有（STM32 CDC 在 Linux 上不独占）。
    """
    litearm = _import_arm_sdk()
    resolved = _resolve_port(litearm, port)
    arm = litearm.Arm(port=resolved).connect()
    try:
        state = arm.get_status_now(timeout=1.5).value
        payload = _state_payload(arm, state, resolved)
    finally:
        try:
            arm.close()
        except Exception:                        # noqa: BLE001
            pass
    if not payload:
        raise RuntimeError("连接成功但没有读到状态帧")
    payload["sdk"] = str(getattr(litearm, "__file__", ""))
    return payload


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
