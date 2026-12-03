# -*- coding: utf-8 -*-
"""重复定位：零重力拖动录制轨迹 → 复现 → 千分表 4 次读数 → 自动极差。"""
from __future__ import annotations

import importlib.util
import math
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ITEMS = REPO / "items"
if str(ITEMS) not in sys.path:
    sys.path.insert(0, str(ITEMS))


def _load_item():
    spec = importlib.util.spec_from_file_location(
        "bench_item_repeat", ITEMS / "arm" / "060_repeat.py")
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

    def __init__(self, answers, run_dir=None, criteria=None):
        self.answers = list(answers)
        self.asked = []
        self.run_dir = run_dir
        self._criteria = dict(criteria or {})
        self.result = None
        self.logs = []

    def criteria(self, name, default=None):
        return self._criteria.get(str(name), default)

    def log(self, text, level="info"):
        self.logs.append((level, str(text)))

    def info(self, text):
        self.log(str(text), "info")

    def ok(self, text):
        self.log(str(text), "ok")

    def warn(self, text):
        self.log(str(text), "warn")

    def error(self, text):
        self.log(str(text), "error")

    def confirm(self, question, default=False):
        return True

    def ask_number(self, question, **kwargs):
        self.asked.append(question)
        if not self.answers:
            return float(kwargs.get("default") or 0.0)
        return self.answers.pop(0)

    def progress(self, fraction, text=""):
        return None

    def sleep(self, seconds):
        time.sleep(min(max(0.0, float(seconds)), 0.001))

    def pass_(self, detail="", data=None):
        self.result = _Result(True, detail, data)
        return self.result

    def fail(self, detail, data=None):
        self.result = _Result(False, detail, data)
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
        return self.arm

    def __exit__(self, *exc):
        return False


class FakeArm:
    n = 7

    def __init__(self, q=None):
        self.q = list(q or [0.0] * 7)
        self.enabled = False

    def enable(self, attempts=12):
        self.enabled = True

    def get_status_now(self, timeout=1.0):
        return _Msg(_State(self.q, self.enabled))

    def get_state(self, refresh=False, **kwargs):
        return self.get_status_now()

    def movej(self, q, speed=1.0):
        self.q = list(q)

    def move_js(self, q, dq=None, tau_ff=None):
        self.q = list(q)

    def zero_g(self, period=0.1):
        return _ZeroG(self)


def _patch_hw(monkeypatch):
    from _common import bench_hw

    config = {"arm": {"speed": 0.2}}
    state = {"arm": FakeArm()}

    monkeypatch.setattr(bench_hw, "section",
                        lambda name: dict(config.get(name) or {}))

    from contextlib import contextmanager

    @contextmanager
    def _session(ctx, *, enable=True):
        yield state["arm"]

    monkeypatch.setattr(bench_hw, "arm_session", _session)
    return state


CRIT = {
    "cycles": 3, "record_s": 0.05, "sample_hz": 200.0,
    "replay_speed": 1.0, "settle_s": 0.0, "enter_settle_s": 0.0,
    "min_travel_rad": 0.0, "hold_hz": 50.0, "max_range_mm": 0.5,
}


def test_trim_static_tail_removes_idle_hold():
    item = _load_item()
    samples = [(i * 0.01, [i * 0.01] * 7) for i in range(100)]
    samples += [(i * 0.01, [0.99] * 7) for i in range(100, 300)]
    trimmed = item._trim_static_tail(samples, keep_s=0.2)
    assert trimmed[-1][0] <= 1.2
    assert len(trimmed) >= 3


def test_from_samples_interpolates_and_dedupes():
    item = _load_item()
    times = [0.0, 0.0, 0.1, 0.2]
    qs = [[0.0] * 7, [1.0] * 7, [2.0] * 7, [3.0] * 7]
    traj = item.Trajectory.from_samples(times, qs)
    assert len(traj.qs) == 3            # 重复时间戳去掉一个
    assert traj.times[0] == 0.0
    assert traj.duration == 0.2
    assert traj.at(0.1) == [2.0] * 7
    # 去重后差分不能产生 inf/nan（固件 ERR 0x03,0x02 就是非有限值）
    assert all(math.isfinite(v) for v in traj.dq_at(0.0))


def test_four_readings_fail_when_range_exceeds_limit(tmp_path, monkeypatch):
    _patch_hw(monkeypatch)
    item = _load_item()
    # 基准 + 3 次复现：0.0 / 0.4 / 0.5 / 0.9 → 极差 0.9 mm
    ctx = FakeCtx([0.0, 0.4, 0.5, 0.9], run_dir=tmp_path, criteria=CRIT)
    item.run(ctx)

    assert ctx.result is not None
    assert ctx.result.passed is False
    assert len(ctx.result.data["readings_mm"]) == 4
    assert ctx.result.data["readings_mm"] == [0.0, 0.4, 0.5, 0.9]
    assert ctx.result.data["spread_mm"] == 0.9
    assert "极差" in ctx.result.detail
    assert len(ctx.asked) == 4
    assert (tmp_path / "trajectories" / "repeat_drag.csv").is_file()


def test_four_readings_pass_within_limit(tmp_path, monkeypatch):
    _patch_hw(monkeypatch)
    item = _load_item()
    ctx = FakeCtx([0.0, 0.1, 0.2, 0.3], run_dir=tmp_path, criteria=CRIT)
    item.run(ctx)

    assert ctx.result is not None
    assert ctx.result.passed is True
    assert ctx.result.data["spread_mm"] == 0.3
    assert "≤" in ctx.result.detail
