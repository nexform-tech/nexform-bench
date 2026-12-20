# -*- coding: utf-8 -*-
"""重复定位：接近方向推断与零重力退出交接（纯逻辑）。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ITEM = REPO / "items" / "arm" / "060_repeat.py"


def _load():
    spec = importlib.util.spec_from_file_location("repeat_item", ITEM)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rp = _load()


def test_approach_dir_uses_last_point_beyond_back_distance():
    target = [0.0, 0.0, 0.030]
    samples = [
        [0.0, 0.0, 0.000, 0.0, 0.0, 0.0],
        [0.0, 0.0, 0.010, 0.0, 0.0, 0.0],
        [0.0, 0.0, 0.020, 0.0, 0.0, 0.0],
        [0.0, 0.0, 0.025, 0.0, 0.0, 0.0],
        [0.0, 0.0, 0.030, 0.0, 0.0, 0.0],
    ]
    vec = rp._approach_dir(samples, target, 0.020)
    assert vec == [0.0, 0.0, 1.0]


def test_approach_dir_falls_back_to_two_millimetres():
    target = [0.0, 0.0, 0.010]
    samples = [
        [0.0, 0.0, 0.005, 0.0, 0.0, 0.0],
        [0.0, 0.0, 0.010, 0.0, 0.0, 0.0],
    ]
    vec = rp._approach_dir(samples, target, 0.020)
    assert vec == [0.0, 0.0, 1.0]


def test_approach_dir_none_when_no_drag():
    target = [0.1, 0.2, 0.3]
    samples = [[0.1, 0.2, 0.3, 0.0, 0.0, 0.0]]
    assert rp._approach_dir(samples, target, 0.020) is None


class _Reject(Exception):
    def __init__(self, code):
        super().__init__(f"ERR [07,{code:02X}]")
        self.code = code


class _FakeArm:
    def __init__(self, rejects):
        self.rejects = rejects
        self.calls = 0

    def movej_sync(self, target, speed=1.0):
        self.calls += 1
        if self.calls <= self.rejects:
            raise _Reject(0x04)
        return None


class _FakeCtx:
    def __init__(self):
        self.sleeps = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)


def test_handoff_retries_zero_g_rejection_then_succeeds():
    arm = _FakeArm(rejects=2)
    ctx = _FakeCtx()
    rp._handoff_move_sync(ctx, arm, [0.0] * 7, speed=0.2, tol=0.06,
                          timeout=1.0)
    assert arm.calls == 3
    assert ctx.sleeps == [0.005, 0.005]


def test_handoff_raises_other_errors_immediately():
    arm = _FakeArm(rejects=0)

    def boom(*_args, **_kwargs):
        raise _Reject(0x03)

    arm.movej_sync = boom
    try:
        rp._handoff_move_sync(_FakeCtx(), arm, [0.0] * 7, speed=0.2,
                              tol=0.06, timeout=1.0)
    except _Reject as exc:
        assert exc.code == 0x03
    else:
        raise AssertionError("非零重力拒绝应立即抛出")
