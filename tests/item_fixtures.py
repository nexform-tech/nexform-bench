# -*- coding: utf-8 -*-
"""测试项全逻辑测试的共用夹具：假 SDK + 临时硬件/判据配置。"""
from __future__ import annotations

from pathlib import Path

import yaml

from conftest import run_child

REPO = Path(__file__).resolve().parents[1]
ITEMS = REPO / "items"
FAKE_SDK = Path(__file__).resolve().parent / "fakesdk"

REAL_ITEMS = [
    "arm.pretest", "arm.home", "arm.estop", "arm.direction",
    "arm.can_retest", "arm.zero_g", "arm.repeat",
    "arm.joint_range", "arm.aging", "arm.soft_limit", "arm.motor_zero",
    "arm.finalizer",
    "ee.gripper_cycles", "ee.hand_cycles", "ee.finalizer",
    "motor.can", "motor.check",
]

HARDWARE = {
    "sdk_paths": [],
    "arm": {
        "port": "", "speed": 0.2,
        "directions": [1, 1, 1, 1, 1, 1, 1],
        "step_rad": 0.05,
        "estop_joint": 1, "estop_motion_rad": 0.15, "estop_delay_s": 0.05,
        "rest": [0] * 7,
        "zero_g_poses": [
            [-0.901, 0.471, -0.779, -1.088, -0.158, -0.665, 0.018],
            [-0.836, -0.931, -0.391, -0.122, 0.724, 0.952, 0.014],
            [-0.490, 0.265, -0.768, -1.938, 0.340, -0.305, 0.243],
        ],
        "test_a": [0.1, 0, 0, 0, 0, 0, 0],
        "test_b": [-0.1, 0, 0, 0, 0, 0, 0],
    },
    "gripper": {
        "channel": "can0", "can_id": 8, "calibration": "",
        "test_stroke_mm": 85.452, "speed_mm_s": 40, "cycles": 2,
    },
    "hand": {
        "driver": "l6", "side": "left", "interface": "can0",
        "fist_pose": [0, 0, 0, 0, 0, 0],
        "open_pose": [100, 50, 100, 100, 100, 100],
        "move_s": 0.01, "thumb_delay_s": 0.0, "cycles": 2,
    },
    "motor": {
        "channel": "can0", "can_id": 1, "type": "DM4310",
        "kp": 30.0, "kd": 1.0, "move_rad": 0.05, "move_s": 0.1,
    },
    "end_effector": {"kind": "gripper"},
}

CRITERIA = {
    "arm.direction": {"settle_s": 0.05, "crosstalk_tol_deg": 5.0},
    "arm.estop": {"settle_s": 0.3, "tail_s": 0.3},
    "arm.zero_g": {"hold_s": 0.2, "enter_settle_s": 0.05,
                   "stop_settle_s": 0.1, "drift_fail_deg": 5.0},
    "arm.repeat": {"cycles": 2, "settle_s": 0.05},
    "ee.gripper_cycles": {"cycles": 2},
    "ee.hand_cycles": {"cycles": 2},
    "arm.can_retest": {"duration_s": 0.4, "sample_hz": 50.0},
    "arm.joint_range": {"speed": 50.0, "hold_s": 0.05,
                        "hold_window_s": 0.05, "sample_hz": 50.0},
    "arm.aging": {"duration_s": 0.5, "speed": 50.0,
                  "sample_hz": 50.0, "log_every_s": 1.0},
    "arm.soft_limit": {"drive_s": 0.2, "drive_hz": 50.0},
    "arm.motor_zero": {
        "stall_s": 0.05, "v_seek": 20.0, "drive_rate": 20.0,
        "seek_timeout_s": 5.0, "axes": "7,6,5,4,3,2,1",
    },
}


def run_with_fake_sdk(tmp_path, env, ids, *, fails: str = "",
                      timeout: float = 120):
    """用假 SDK 跑指定测试项（完整逻辑，不 --fake 短路）。"""
    hw_config = tmp_path / "hardware.yaml"
    hw_config.write_text(yaml.safe_dump(HARDWARE, allow_unicode=True),
                         encoding="utf-8")
    criteria = tmp_path / "criteria.yaml"
    criteria.write_text(yaml.safe_dump(CRITERIA, allow_unicode=True),
                        encoding="utf-8")

    child_env = dict(env)
    child_env["NEXFORM_BENCH_SDK_PATHS"] = str(FAKE_SDK)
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
