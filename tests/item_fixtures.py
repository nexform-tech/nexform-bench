# -*- coding: utf-8 -*-
"""测试项全逻辑测试的共用夹具：假 SDK + 临时硬件/判据配置。"""
from __future__ import annotations

import os
from pathlib import Path

import yaml

from conftest import run_child

REPO = Path(__file__).resolve().parents[1]
ITEMS = REPO / "items"
FAKE_SDK = Path(__file__).resolve().parent / "fakesdk"
TOOL_SRC = REPO / "sdk" / "litearm-tool-trajectory" / "src"

REAL_ITEMS = [
    "arm.pretest", "arm.home", "arm.estop", "arm.direction",
    "arm.can_retest", "arm.zero_g", "arm.repeat",
    "arm.joint_range", "arm.aging", "arm.soft_limit", "arm.finalizer",
]

HARDWARE = {
    "sdk_paths": [],
    "arm": {
        "port": "", "speed": 0.2,
        "directions": [1, 1, 1, 1, 1, 1, 1],
        "step_rad": 0.05,
        "estop_joint": 1, "estop_motion_rad": 0.15, "estop_delay_s": 0.05,
        "gravity": [0.0, 0.0, -9.81], "gravity_tol": 0.5,
        "rest": [0] * 7,
        "zero_g_poses": [
            [-0.901, 0.471, -0.779, -1.088, -0.158, -0.665, 0.018],
            [-0.836, -0.931, -0.391, -0.122, 0.724, 0.952, 0.014],
            [-0.490, 0.265, -0.768, -1.938, 0.340, -0.305, 0.243],
        ],
    },
}

CRITERIA = {
    "arm.direction": {"settle_s": 0.05, "crosstalk_tol_deg": 5.0},
    "arm.estop": {"settle_s": 0.3, "tail_s": 0.3},
    "arm.zero_g": {"hold_s": 0.2, "enter_settle_s": 0.05,
                   "stop_settle_s": 0.1, "drift_fail_deg": 5.0},
    "arm.repeat": {
        "rounds": 2, "hold_s": 0.1, "settle_s": 0.02,
        "stop_settle_s": 0.05, "enter_settle_s": 0.02,
        "min_span_rad": 0.0, "prompt_timeout_s": 5.0,
    },
    "arm.can_retest": {"duration_s": 0.4, "sample_hz": 50.0},
    "arm.joint_range": {"speed": 50.0, "hold_s": 0.05,
                        "hold_window_s": 0.05, "sample_hz": 50.0},
    "arm.aging": {"duration_s": 0.5, "speed": 50.0,
                  "sample_hz": 50.0, "log_every_s": 1.0},
    "arm.soft_limit": {"drive_s": 0.2, "drive_hz": 50.0},
}


def run_with_fake_sdk(tmp_path, env, ids, *, fails: str = "",
                      timeout: float = 120, hardware_extra=None):
    """用假 SDK 跑指定测试项（完整逻辑，不 --fake 短路）。"""
    hardware = dict(HARDWARE)
    hardware.update(dict(hardware_extra or {}))
    hw_config = tmp_path / "hardware.yaml"
    hw_config.write_text(yaml.safe_dump(hardware, allow_unicode=True),
                         encoding="utf-8")
    criteria = tmp_path / "criteria.yaml"
    criteria.write_text(yaml.safe_dump(CRITERIA, allow_unicode=True),
                        encoding="utf-8")

    child_env = dict(env)
    child_env["NEXFORM_BENCH_SDK_PATHS"] = os.pathsep.join([
        str(FAKE_SDK), str(TOOL_SRC),
    ])
    child_env["NEXFORM_BENCH_HW_CONFIG"] = str(hw_config)
    child_env["NEXFORM_BENCH_AUTO_CONFIRM"] = "1"
    if fails:
        child_env["FAKESDK_FAIL"] = fails

    log_dir = tmp_path / "run"
    proc, events = run_child(
        log_dir, [ITEMS], list(ids), child_env,
        "--criteria-file", str(criteria), timeout=timeout)
    return proc, events, log_dir


def ends_by_id(events) -> dict:
    return {e["item"]: e for e in events
            if e.get("t") == "item_end" and e.get("item")}
