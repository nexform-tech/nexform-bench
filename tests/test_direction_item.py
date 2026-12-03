# -*- coding: utf-8 -*-
"""`arm.direction` 的 IMU 标定采样位形与 IMU 状态标注（#11 / #13）。

用进程内假臂 + 假 IMU 跑完整 `run(ctx)`：

- 标定必须在 `_cal_pose` 之后按**实测标定位姿**逐轴采样，不能再被拉回启动位形
  （零位各轴共线，符号解退化 gap≈1）；
- 收尾回到进入本项时的原始位形；
- `imu.enabled=false` 时结果明确标注「仅编码器判据」，并给出 imu_enabled/imu_used。
"""
from __future__ import annotations

import importlib
import importlib.util
import math
import sys
import types
from contextlib import contextmanager
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
ITEMS = REPO / "items"
if str(ITEMS) not in sys.path:
    sys.path.insert(0, str(ITEMS))

CAL_Q_DEG = "0,15,15,-15,15,10,15"


def _load_item():
    spec = importlib.util.spec_from_file_location(
        "bench_item_direction", ITEMS / "arm" / "040_direction.py")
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

    def __init__(self, criteria=None):
        self._criteria = dict(criteria or {})
        self.logs = []
        self.result = None

    def criteria(self, name, default=None):
        return self._criteria.get(str(name), default)

    def log(self, text, level="info"):
        self.logs.append((level, str(text)))

    def info(self, text):
        self.log(text, "info")

    def ok(self, text):
        self.log(text, "ok")

    def warn(self, text):
        self.log(text, "warn")

    def error(self, text):
        self.log(text, "error")

    def confirm(self, question, default=False):
        return True

    def choose(self, question, choices, default=None):
        return default if default is not None else choices[0]

    def sleep(self, seconds):                    # 假臂瞬时到位，无需真等
        return None

    def pass_(self, detail="", data=None):
        self.result = _Result(True, detail, data)
        return self.result

    def fail(self, detail, data=None):
        self.result = _Result(False, detail, data)
        return self.result


class _JointState:
    def __init__(self, q):
        self.q = float(q)
        self.err = 1


class _State:
    def __init__(self, q, enabled):
        self.q = list(q)
        self.n = len(q)
        self.enabled = bool(enabled)
        self.faulted = False
        self.joints = [_JointState(v) for v in q]


class _Msg:
    def __init__(self, value):
        self.value = value


class _Param:
    def __init__(self, q_min, q_max):
        self.q_min = float(q_min)
        self.q_max = float(q_max)


class _Params:
    def __init__(self, limits):
        self._limits = limits

    def get_joint_param(self, index, timeout=1.0):
        return _Msg(_Param(self._limits[0][index], self._limits[1][index]))


class _License:
    uid_hex = "00112233445566778899aabb"
    state = 1
    activated = True


class FakeArm:
    def __init__(self, q, limits):
        self.q = list(q)
        self._limits = (list(limits[0]), list(limits[1]))
        self.enabled = False
        self.moves = []

    def enable(self, attempts=12):
        self.enabled = True

    def license(self, timeout=2.0):
        return _License()

    def movej(self, q, speed=1.0):
        self.moves.append([float(v) for v in q])
        self.q = [max(self._limits[0][i], min(self._limits[1][i], float(v)))
                  for i, v in enumerate(q)]

    def get_status_now(self, timeout=1.0):
        return _Msg(_State(self.q, self.enabled))

    @property
    def params(self):
        return _Params(self._limits)


class _Snapshot:
    quat = (1.0, 0.0, 0.0, 0.0)


class FakeReader:
    port = "/dev/fake-imu"

    def __init__(self, port="", log=None):
        self.port = port or self.port

    def open(self):
        return self

    def read_mode(self, attempts=2):
        return None

    def snapshot(self):
        return _Snapshot()

    def close(self):
        return None


def _fake_imu_module(*, open_error=None, calibrate_recs=None):
    module = types.ModuleType("_common.imu")
    module.DEFAULT_CAL_Q_DEG = CAL_Q_DEG
    module.MIN_SOLVE_GAP = 3.0
    module.ImuError = RuntimeError

    class _USB(FakeReader):
        def open(self):
            if open_error is not None:
                raise open_error
            return self

    module.WitMotionUSB = _USB
    module.load_mount = lambda path=None, *, log=None: {
        "source": "fake", "gap": 6.8}
    module.parse_cal_q = lambda text: [
        math.radians(float(v)) for v in str(text).split(",")]
    module.delta_rotvec = lambda a, b: (0.0, 0.0, 0.0)
    module.imu_verdict = lambda mount, q, step, index, before, after: {
        "ok": True, "ratio": 1.0, "axis_err_deg": 0.5,
        "measured_deg": round(math.degrees(abs(step)), 2),
        "step_deg": round(math.degrees(abs(step)), 2)}

    def _calibrate(recs, *, log=None):
        if calibrate_recs is not None:
            calibrate_recs.update({int(k): dict(v) for k, v in recs.items()})
        return {"ok": False, "error": "测试桩：不保存", "gap": 1.0}

    module.calibrate = _calibrate
    module.save_mount = lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("标定失败时不应保存"))
    return module


@pytest.fixture
def direction_env(monkeypatch):
    from _common import bench_hw, direction

    state = {
        "config": {
            "arm": {"speed": 0.2, "step_rad": 0.05},
            "imu": {"enabled": False, "cal_file": "var/imu_mount.json",
                    "cal_q_deg": CAL_Q_DEG},
        },
        "arm": None,
        "moves": [],
        "calibrate_recs": {},
    }

    def _section(name):
        return dict(state["config"].get(name) or {})

    @contextmanager
    def _session(ctx, *, enable=True):
        yield state["arm"]

    monkeypatch.setattr(bench_hw, "section", _section)
    monkeypatch.setattr(bench_hw, "arm_session", _session)
    state["limits"] = (list(direction.FW_QMIN), list(direction.FW_QMAX))
    state["arm"] = FakeArm([0.0] * 7, state["limits"])
    return state


def _install_imu(monkeypatch, module):
    package = importlib.import_module("_common")
    monkeypatch.setitem(sys.modules, "_common.imu", module)
    monkeypatch.setattr(package, "imu", module, raising=False)


def test_calibration_samples_at_cal_pose_then_returns_to_start(
        direction_env, monkeypatch):
    """#13：标定逐轴采样用 `_cal_pose` 后的实测位形，不能再回 q0。"""
    recs = direction_env["calibrate_recs"]
    _install_imu(monkeypatch, _fake_imu_module(calibrate_recs=recs))

    item = _load_item()
    ctx = FakeCtx({"imu_calibrate": True, "settle_s": 0.0,
                   "crosstalk_tol_deg": 5.0, "max_retries": 0})
    item.run(ctx)

    assert ctx.result is not None
    cal_pose = [math.radians(float(v)) for v in CAL_Q_DEG.split(",")]
    # 每个关节的采样起点都应落在弯好的标定位姿上
    assert set(recs) == set(range(7)), recs
    for index, rec in recs.items():
        for got, want in zip(rec["q_before"], cal_pose):
            assert abs(got - want) <= 0.02, (index, rec["q_before"])
        # 本轴确实从标定位姿上多走了一步
        assert abs(rec["q_before"][index] - cal_pose[index]) <= 0.02

    arm = direction_env["arm"]
    # 逐轴步进目标除目标轴外都应等于标定位姿（不是启动零位）
    stepped = [m for m in arm.moves
               if any(abs(v) > 1e-9 for v in m)]
    assert stepped, "没有任何逐轴步进动作"
    for move in stepped:
        for index in range(7):
            if abs(move[index] - cal_pose[index]) > 0.06:
                # 只允许本轴的 ±step 偏差
                assert abs(abs(move[index] - cal_pose[index]) - 0.05) < 1e-6, move
    # 收尾必须回到进入本项时的原始位形（零位），不能停在标定位姿
    assert max(abs(v) for v in arm.moves[-1]) < 1e-9, arm.moves[-1]


def test_imu_disabled_marks_encoder_only(direction_env, monkeypatch):
    """#11：imu.enabled=false 时结果明确标注仅编码器判据。"""
    _install_imu(monkeypatch, _fake_imu_module())
    direction_env["config"]["imu"]["enabled"] = False

    item = _load_item()
    ctx = FakeCtx({"settle_s": 0.0, "crosstalk_tol_deg": 5.0})
    item.run(ctx)

    assert ctx.result is not None
    assert ctx.result.data["imu_enabled"] is False
    assert ctx.result.data["imu_used"] is False
    assert ctx.result.data["imu_mode"] == "encoder_only"
    assert "仅编码器判据" in ctx.result.detail
    assert any("仅做编码器判据" in text or "只做编码器判据" in text
               for _level, text in ctx.logs)
    assert all(row["imu"] is None for row in ctx.result.data["rows"])


def test_imu_enabled_uses_verdict(direction_env, monkeypatch):
    """#11：imu.enabled=true 时 IMU 参与判定，结果标记含 IMU。"""
    _install_imu(monkeypatch, _fake_imu_module())
    direction_env["config"]["imu"]["enabled"] = True

    item = _load_item()
    ctx = FakeCtx({"settle_s": 0.0, "crosstalk_tol_deg": 5.0})
    item.run(ctx)

    assert ctx.result is not None
    assert ctx.result.passed, ctx.result.detail
    assert ctx.result.data["imu_enabled"] is True
    assert ctx.result.data["imu_used"] is True
    assert ctx.result.data["imu_mode"] == "verdict"
    assert "含 IMU" in ctx.result.detail
    assert all(row["imu"] is not None for row in ctx.result.data["rows"])


def test_imu_enabled_but_unavailable_fails(direction_env, monkeypatch):
    """#11：enabled=true 但 IMU 打不开时直接失败，不静默退化。"""
    _install_imu(monkeypatch, _fake_imu_module(
        open_error=RuntimeError("no device")))
    direction_env["config"]["imu"]["enabled"] = True

    item = _load_item()
    ctx = FakeCtx({"settle_s": 0.0, "crosstalk_tol_deg": 5.0})
    item.run(ctx)

    assert ctx.result is not None
    assert ctx.result.passed is False
    assert "IMU 不可用" in ctx.result.detail
