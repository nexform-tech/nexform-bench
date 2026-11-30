# -*- coding: utf-8 -*-
"""负向测试：假 SDK 故意坏掉时，测试项必须判失败。

证明判据有判别力 —— 不是"永远通过"的绿灯。
"""
from __future__ import annotations

from item_fixtures import ends_by_id, run_with_fake_sdk


def test_estop_without_latch_fails(tmp_path, env):
    proc, events, _log = run_with_fake_sdk(
        tmp_path, env, ["arm.estop"], fails="estop_nolatch")
    assert proc.returncode == 0
    end = ends_by_id(events)["arm.estop"]
    assert end["status"] == "fail"
    assert "锁存" in end["detail"]


def test_gripper_close_failure_fails(tmp_path, env):
    proc, events, _log = run_with_fake_sdk(
        tmp_path, env, ["ee.gripper_cycles"], fails="gripper_close")
    end = ends_by_id(events)["ee.gripper_cycles"]
    assert end["status"] == "fail"
    assert "开合失败" in end["detail"]


def test_hand_stuck_fails(tmp_path, env):
    proc, events, _log = run_with_fake_sdk(
        tmp_path, env, ["ee.hand_cycles"], fails="hand_stuck")
    end = ends_by_id(events)["ee.hand_cycles"]
    assert end["status"] == "fail"
    assert "没有按预期变化" in end["detail"]


def test_motor_stuck_fails(tmp_path, env):
    proc, events, _log = run_with_fake_sdk(
        tmp_path, env, ["motor.check"], fails="motor_stuck")
    end = ends_by_id(events)["motor.check"]
    assert end["status"] == "fail"
    assert "位移" in end["detail"]


def test_healthy_run_still_passes(tmp_path, env):
    """同一套夹具，不注入故障时必须通过（防止负向测试本身写错）。"""
    proc, events, _log = run_with_fake_sdk(
        tmp_path, env,
        ["arm.estop", "ee.gripper_cycles", "ee.hand_cycles", "motor.check"])
    ends = ends_by_id(events)
    assert {item: end["status"] for item, end in ends.items()} == {
        "arm.estop": "pass",
        "ee.gripper_cycles": "pass",
        "ee.hand_cycles": "pass",
        "motor.check": "pass",
    }
