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


def test_healthy_run_still_passes(tmp_path, env):
    """同一套夹具，不注入故障时必须通过（防止负向测试本身写错）。"""
    proc, events, _log = run_with_fake_sdk(
        tmp_path, env, ["arm.estop"])
    ends = ends_by_id(events)
    assert {item: end["status"] for item, end in ends.items()} == {
        "arm.estop": "pass",
    }
