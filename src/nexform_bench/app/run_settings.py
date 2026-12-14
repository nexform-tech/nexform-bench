# -*- coding: utf-8 -*-
"""运行参数：界面上的运动速度与末端负载，写进本次运行的 hardware.yaml。

测试项通过 `_common/bench_hw` 读 `config/hardware.yaml`，而 `bench_hw` 认
`NEXFORM_BENCH_HW_CONFIG` 指向的文件。上位机在开始测试时把界面参数合并成一份
运行专用配置放进运行目录，再把路径传给子进程——**不修改随包的只读配置**，
也不影响下一次运行。

`hardware.yaml` 本身就是这次运行的记录：日志目录里留一份，事后能查当时用的
速度与负载。
"""
from __future__ import annotations

import math
import os
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict

import yaml

from .bluetooth_status import BluetoothError, normalize_mac

SPEED_MIN, SPEED_MAX = 0.05, 1.0
#: 轨迹回放是时间轴倍率（>1 也可以），和 movej 速度倍率不是同一个量。
#: 0 = 自动按固件逐关节 vel_max 的上限；正数 = 请求倍率（运行时再封顶）。
TRAJECTORY_SPEED_MIN, TRAJECTORY_SPEED_MAX = 0.0, 20.0
TRAJECTORY_SPEED_DEFAULT = 1.0
MASS_MIN, MASS_MAX = 0.0, 20.0
COM_ABS_MAX = 1.0
#: 重复定位：到点后停稳多久再测（arm.repeat.hold_s）。
HOLD_MIN, HOLD_MAX = 0.5, 120.0
HOLD_DEFAULT = 10.0
#: 界面默认的 DXL360S 蓝牙地址（台架已配对的 360S40CF）。
#: 现场在界面上改，随本次运行写进 hardware.yaml；留空 = 不用蓝牙。
DEFAULT_DXL_BLUETOOTH = "49:F9:E5:CA:DB:88"


def hardware_config_path(root: Path) -> Path:
    """本次运行读取的硬件配置：环境变量优先（多工位/测试）。"""
    override = os.environ.get("NEXFORM_BENCH_HW_CONFIG", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(root) / "config" / "hardware.yaml"


def criteria_config_path(root: Path) -> Path:
    """本次运行的判据配置文件：环境变量优先（多工位/测试）。"""
    override = os.environ.get("NEXFORM_BENCH_CRITERIA_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(root) / "config" / "criteria.yaml"


def read_criteria(path: Path) -> dict:
    """读判据覆盖文件；缺失/为空返回空字典。"""
    path = Path(path).expanduser()
    if not path.is_file():
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return data if isinstance(data, dict) else {}


def read_hardware(path: Path) -> dict:
    """读硬件配置；文件缺失/为空时返回空字典。"""
    path = Path(path).expanduser()
    if not path.is_file():
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return data if isinstance(data, dict) else {}


def _finite(name: str, value: Any) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} 不是数值：{value!r}") from None
    if not math.isfinite(out):
        raise ValueError(f"{name} 非有限：{value!r}")
    return out


def normalize_settings(settings: dict) -> Dict[str, Any]:
    """校验并规范化界面参数；越界直接报错（不悄悄钳成另一个值）。"""
    speed = _finite("运动速度", settings.get("speed", 0.2))
    if not SPEED_MIN <= speed <= SPEED_MAX:
        raise ValueError(
            f"运动速度需在 [{SPEED_MIN:g}, {SPEED_MAX:g}] 之间：{speed:g}")
    trajectory_speed = _finite(
        "轨迹回放速度",
        settings.get("trajectory_speed", TRAJECTORY_SPEED_DEFAULT))
    if not TRAJECTORY_SPEED_MIN <= trajectory_speed <= TRAJECTORY_SPEED_MAX:
        raise ValueError(
            "轨迹回放速度需在 "
            f"[{TRAJECTORY_SPEED_MIN:g}, {TRAJECTORY_SPEED_MAX:g}] 之间"
            f"（0 = 自动按硬件上限）：{trajectory_speed:g}")
    enabled = bool(settings.get("payload_enabled", False))
    mass = _finite("末端质量", settings.get("mass", 0.0))
    if not MASS_MIN <= mass <= MASS_MAX:
        raise ValueError(
            f"末端质量需在 [{MASS_MIN:g}, {MASS_MAX:g}] kg 之间：{mass:g}")
    raw_com = settings.get("com") or [0.0, 0.0, 0.0]
    if len(raw_com) != 3:
        raise ValueError(f"质心需 3 个分量，实际 {len(raw_com)}")
    com = [_finite(f"质心[{axis}]", value)
           for axis, value in zip(("x", "y", "z"), raw_com)]
    for axis, value in zip(("x", "y", "z"), com):
        if abs(value) > COM_ABS_MAX:
            raise ValueError(
                f"质心 {axis} 需在 ±{COM_ABS_MAX:g} m 内：{value:g}")
    repeat_hold_s = _finite(
        "重复定位停稳时间", settings.get("repeat_hold_s", HOLD_DEFAULT))
    if not HOLD_MIN <= repeat_hold_s <= HOLD_MAX:
        raise ValueError(
            "重复定位停稳时间需在 "
            f"[{HOLD_MIN:g}, {HOLD_MAX:g}] s 之间：{repeat_hold_s:g}")
    try:
        dxl_bluetooth = normalize_mac(settings.get("dxl_bluetooth", ""))
    except BluetoothError as exc:
        raise ValueError(str(exc)) from None
    return {"speed": speed, "trajectory_speed": trajectory_speed,
            "payload_enabled": enabled, "mass": mass, "com": com,
            "repeat_hold_s": repeat_hold_s,
            "dxl_bluetooth": dxl_bluetooth}


def merge_hardware(base: dict, settings: dict) -> dict:
    """把界面参数合并进硬件配置，返回新字典（不改调用方的对象）。

    - `arm.speed`：movej 速度倍率，所有动作项都读它
    - `arm.trajectory_speed`：轨迹回放时间倍率，老化/满行程等轨迹项读它
    - `end_effector.mass_kg/com_m`：勾选 = 写入；不勾选 = `null`（保持固件当前
      payload，测试项据此跳过 0x28）
    - `dxl.bluetooth`：界面管理的 DXL360S 蓝牙地址（仅当本次设置里带了才覆盖）
    """
    values = normalize_settings(settings)
    out = deepcopy(base or {})
    arm = out.setdefault("arm", {})
    if not isinstance(arm, dict):
        arm = out["arm"] = {}
    arm["speed"] = values["speed"]
    arm["trajectory_speed"] = values["trajectory_speed"]

    if "dxl_bluetooth" in settings:
        dxl = out.get("dxl")
        if not isinstance(dxl, dict):
            dxl = out["dxl"] = {}
        dxl["bluetooth"] = values["dxl_bluetooth"]

    ee = out.get("end_effector")
    if not isinstance(ee, dict):
        ee = out["end_effector"] = {}
    if values["payload_enabled"]:
        ee["mass_kg"] = values["mass"]
        ee["com_m"] = list(values["com"])
    else:
        ee["mass_kg"] = None
    return out


def write_runtime_hardware(base_path: Path, out_path: Path,
                           settings: dict) -> Path:
    """生成运行专用 hardware.yaml，返回其路径。"""
    merged = merge_hardware(read_hardware(base_path), settings)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(merged, allow_unicode=True, sort_keys=False)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, out_path)
    return out_path


def merge_criteria(base: dict, settings: dict) -> dict:
    """把界面参数合并进判据覆盖，返回新字典（不改调用方）。

    目前只有重复定位的停稳时间：`arm.repeat.hold_s`。其余判据保持文件原值。
    """
    values = normalize_settings(settings)
    out = deepcopy(base or {})
    repeat = out.get("arm.repeat")
    if not isinstance(repeat, dict):
        repeat = out["arm.repeat"] = {}
    repeat["hold_s"] = values["repeat_hold_s"]
    return out


def write_runtime_criteria(base_path: Path, out_path: Path,
                           settings: dict) -> Path:
    """生成运行专用 criteria.yaml，返回其路径。"""
    merged = merge_criteria(read_criteria(base_path), settings)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(merged, allow_unicode=True, sort_keys=False)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, out_path)
    return out_path
