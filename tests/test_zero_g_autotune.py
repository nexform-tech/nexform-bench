# -*- coding: utf-8 -*-
"""零重力自动补偿调节：漂移 → 找关节/方向 → ±10% → 重测，最多 3 轮。"""
from __future__ import annotations

import importlib
import importlib.util
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ITEMS = REPO / "items"
if str(ITEMS) not in sys.path:
    sys.path.insert(0, str(ITEMS))


def _load_item():
    spec = importlib.util.spec_from_file_location(
        "bench_item_zero_g", ITEMS / "arm" / "050_zero_g.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Result:
    def __init__(self, passed, detail="", data=None):
        self.passed = passed
        self.detail = detail
        self.data = dict(data or {})
        self.skipped = False


class FakeCtx:
    fake = False

    def __init__(self, criteria, run_dir=None):
        self._criteria = dict(criteria)
        self.run_dir = run_dir
        self.result = None
        self.logs = []

    def criteria(self, name, default=None):
        return self._criteria.get(str(name), default)

    def log(self, text, level="info"):
        self.logs.append((level, str(text)))

    def info(self, text):
        self.log(str(text), "info")

    def warn(self, text):
        self.log(str(text), "warn")

    def error(self, text):
        self.log(str(text), "error")

    def sleep(self, seconds):
        time.sleep(min(max(0.0, float(seconds)), 0.001))

    def pass_(self, detail="", data=None):
        self.result = _Result(True, detail, data)
        return self.result

    def fail(self, detail, data=None):
        self.result = _Result(False, detail, data)
        return self.result

    def skip(self, reason=""):
        self.result = _Result(True, reason, {})
        return self.result


class _Joint:
    err = 1


class _State:
    def __init__(self, q, enabled):
        self.q = list(q)
        self.n = len(q)
        self.enabled = bool(enabled)
        self.faulted = False
        self.fault_axes = []
        self.joints = [_Joint() for _ in q]


class _Msg:
    def __init__(self, value):
        self.value = value


class _ZeroG:
    def __init__(self, arm):
        self.arm = arm

    def __enter__(self):
        self.arm._zg = True
        self.arm._zg_reads = 0
        return self.arm

    def __exit__(self, *exc):
        self.arm._zg = False
        return False


class FakeArm:
    """零重力下 J4 的漂移由 drag_gain 与目标补偿值的差决定。

    comp < target → q4 下降（下垂）；comp > target → 上升（上漂）。
    """

    n = 7

    def __init__(self, target_comp):
        self.q = [0.0] * 7
        self.enabled = False
        self.target_comp = float(target_comp)
        self._ff = {7: [1.0] * 7, 16: [0.6] * 7}
        self._zg = False
        self._zg_reads = 0

    def enable(self, attempts=12):
        self.enabled = True

    def home(self, timeout=None):
        self.q = [0.0] * 7
        self._zg = False

    def movej(self, q, speed=1.0):
        self.q = [float(v) for v in q]

    def get_status_now(self, timeout=1.0):
        if self._zg:
            self._zg_reads += 1
            if self._zg_reads > 1:
                delta = 0.002 * (self._ff[16][3] - self.target_comp)
                self.q[3] += delta
        return _Msg(_State(self.q, self.enabled))

    def get_state(self, refresh=False, **kwargs):
        return self.get_status_now()

    def get_tcp(self, timeout=0.6):
        return _Msg((0.0, 0.0, self.q[3], 0.0, 0.0, 0.0))

    def zero_g(self, period=0.1):
        return _ZeroG(self)

    def get_ff_vec(self, item, timeout=1.0):
        return _Msg(list(self._ff.get(int(item), [0.0] * 7)))

    def set_ff_vec(self, item, values):
        if len(values) != 7:
            raise ValueError("set_ff_vec 需 7 值")
        self._ff[int(item)] = [float(v) for v in values]


def _patch_hw(monkeypatch, arm, poses):
    from contextlib import contextmanager

    from _common import bench_hw

    config = {"arm": {"speed": 0.2, "zero_g_poses": poses}}
    monkeypatch.setattr(bench_hw, "section",
                        lambda name: dict(config.get(name) or {}))

    @contextmanager
    def _session(ctx, *, enable=True):
        yield arm

    monkeypatch.setattr(bench_hw, "arm_session", _session)


CRIT = {
    "hold_s": 0.1, "enter_settle_s": 0.0, "stop_settle_s": 0.0,
    "sample_hz": 500.0, "drift_warn_deg": 0.2, "drift_fail_deg": 0.5,
    "auto_tune": True, "tune_param": "drag_gain", "tune_start": 0.6,
    "tune_step": 0.1, "tune_max_rounds": 3, "tune_min": 0.0,
    "tune_max": 1.0, "tune_dir_eps_m": 0.00001,
}

POSES = [[0.0] * 7, [0.1, 0.0, 0.0, -0.1, 0.0, 0.0, 0.0],
         [-0.1, 0.0, 0.0, 0.1, 0.0, 0.0, 0.0]]


def test_direction_and_next_comp_helpers():
    item = _load_item()
    assert item._direction_from_z(0.5, 0.4, 0.00001) == "sag"
    assert item._direction_from_z(0.5, 0.6, 0.00001) == "float"
    assert item._direction_from_z(0.5, 0.5, 0.00001) is None
    assert item._next_comp(0.6, "sag", 0.1, 0.0, 1.0) == 0.7
    assert item._next_comp(0.6, "float", 0.1, 0.0, 1.0) == 0.5
    assert item._next_comp(1.0, "float", 0.1, 0.0, 1.0) == 0.9
    assert item._next_comp(0.0, "sag", 0.1, 0.0, 1.0) == 0.1


def test_tuning_converges_after_two_rounds(tmp_path, monkeypatch):
    arm = FakeArm(target_comp=0.8)
    _patch_hw(monkeypatch, arm, POSES)
    item = _load_item()
    ctx = FakeCtx(CRIT, run_dir=tmp_path)
    item.run(ctx)

    assert ctx.result is not None
    assert ctx.result.passed is True, ctx.result.detail
    data = ctx.result.data
    assert data["attempts"] == 2
    assert [row["joint"] for row in data["tuning"]] == [4, 4]
    assert [row["direction"] for row in data["tuning"]] == ["sag", "sag"]
    assert [row["after"] for row in data["tuning"]] == [0.7, 0.8]
    # 只写 RAM，结束后恢复原值 0.6
    assert arm._ff[16][3] == 0.6
    assert data["restored"] is True


def test_unrecoverable_arm_is_rejected_after_three_rounds(tmp_path, monkeypatch):
    arm = FakeArm(target_comp=2.0)      # 3 次 ±10% 也追不上 → 判打回
    _patch_hw(monkeypatch, arm, POSES)
    item = _load_item()
    ctx = FakeCtx(CRIT, run_dir=tmp_path)
    item.run(ctx)

    assert ctx.result is not None
    assert ctx.result.passed is False
    assert "打回" in ctx.result.detail
    assert ctx.result.data["attempts"] == 3
    assert len(ctx.result.data["tuning"]) == 3
    assert arm._ff[16][3] == 0.6


def test_float_up_reduces_compensation(tmp_path, monkeypatch):
    arm = FakeArm(target_comp=0.2)      # 上漂 → 每次减 0.1
    _patch_hw(monkeypatch, arm, POSES)
    item = _load_item()
    ctx = FakeCtx(CRIT, run_dir=tmp_path)
    item.run(ctx)

    assert ctx.result is not None
    assert ctx.result.passed is False
    assert [row["direction"] for row in ctx.result.data["tuning"]] == [
        "float", "float", "float"]
    assert [row["after"] for row in ctx.result.data["tuning"]] == [
        0.5, 0.4, 0.3]
