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

import json
import math
import os
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, Iterable, List

import yaml

SETTINGS_VERSION = 1
UI_SETTINGS_NAME = "ui_settings.json"

SPEED_MIN, SPEED_MAX = 0.05, 1.0
MASS_MIN, MASS_MAX = 0.0, 20.0
COM_ABS_MAX = 1.0


def hardware_config_path(root: Path) -> Path:
    """本次运行读取的硬件配置：环境变量优先（多工位/测试）。"""
    override = os.environ.get("NEXFORM_BENCH_HW_CONFIG", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(root) / "config" / "hardware.yaml"


def read_hardware(path: Path) -> dict:
    """读硬件配置；文件缺失/为空时返回空字典。"""
    path = Path(path).expanduser()
    if not path.is_file():
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return data if isinstance(data, dict) else {}


def _settings_file(write_root: Path) -> Path:
    return Path(write_root) / "var" / UI_SETTINGS_NAME


def read_ui_settings(write_root: Path) -> dict:
    """读上一次界面保存的参数；坏文件按空处理（不挡启动）。"""
    path = _settings_file(write_root)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh) or {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_ui_settings(write_root: Path, settings: dict) -> Path:
    """保存界面参数（先写临时文件再替换，避免半截文件）。"""
    path = _settings_file(write_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": SETTINGS_VERSION}
    payload.update(settings)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return path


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
    return {"speed": speed, "payload_enabled": enabled,
            "mass": mass, "com": com}


def merge_hardware(base: dict, settings: dict) -> dict:
    """把界面参数合并进硬件配置，返回新字典（不改调用方的对象）。

    - `arm.speed`：movej 速度倍率，所有动作项都读它
    - `end_effector.mass_kg/com_m`：勾选 = 写入；不勾选 = `null`（保持固件当前
      payload，测试项据此跳过 0x28）
    """
    values = normalize_settings(settings)
    out = deepcopy(base or {})
    arm = out.setdefault("arm", {})
    if not isinstance(arm, dict):
        arm = out["arm"] = {}
    arm["speed"] = values["speed"]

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
