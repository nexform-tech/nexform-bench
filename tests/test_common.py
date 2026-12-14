from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexform_bench.runner.context import ItemSkipped

ITEMS = Path(__file__).resolve().parents[1] / "items"
if str(ITEMS) not in sys.path:
    sys.path.insert(0, str(ITEMS))

from _common import bench_hw as hw  # noqa: E402


class _Ctx:
    def __init__(self):
        self.messages = []

    def skip(self, reason):
        raise ItemSkipped(reason)

    def info(self, text):
        self.messages.append(text)

    def warn(self, text):
        self.messages.append(text)

    def error(self, text):
        self.messages.append(text)


class _LimitArm:
    def __init__(self, q, lo=-1.0, hi=1.0):
        self.q = [float(v) for v in q]
        self.lo = float(lo)
        self.hi = float(hi)
        self.homed = False

    @property
    def params(self):
        return SimpleNamespace(
            all_joint_params=lambda: [
                SimpleNamespace(q_min=self.lo, q_max=self.hi)
                for _ in range(7)])

    def get_status_now(self, timeout=0.5):
        return SimpleNamespace(value=SimpleNamespace(q=list(self.q)))

    def home(self, *, timeout=None):
        self.homed = True
        self.q = [0.0] * 7


def test_ensure_inside_limits_homes_only_when_needed():
    inside = _LimitArm([0.0] * 7)
    assert hw.ensure_inside_limits(_Ctx(), inside) is False
    assert inside.homed is False

    outside = _LimitArm([0.0, 0.0, 0.0, 1.5, 0.0, 0.0, 0.0])
    ctx = _Ctx()
    assert hw.ensure_inside_limits(ctx, outside) is True
    assert outside.homed is True
    assert outside.q == [0.0] * 7
    assert any("软限位" in text for text in ctx.messages)


def test_trajectory_peak_dq_and_speed_cap():
    dqs = [[1.0, 0.0], [0.5, 2.0]]
    assert hw.trajectory_peak_dq(dqs) == [1.0, 2.0]
    # J2 的 3.0 / 2.0 = 1.5 是更紧的约束。
    assert hw.trajectory_speed_cap([6.0, 3.0], [1.0, 2.0]) == (1.5, 1)
    assert hw.trajectory_speed_cap([6.0, 3.0], [0.0, 0.0]) is None


def test_joint_velocity_limits_reads_firmware_values():
    class Arm:
        n = 2

        @property
        def params(self):
            return SimpleNamespace(
                get_joint_motion=lambda idx, timeout=1.0: SimpleNamespace(
                    value=SimpleNamespace(vel_max=5.0 + idx)))

    assert hw.joint_velocity_limits(Arm()) == [5.0, 6.0]


def test_hardware_config_loads():
    cfg = hw.load_config()
    assert cfg["arm"]["estop_joint"] == 1
    assert "gripper" not in cfg
    assert "hand" not in cfg
    assert cfg["end_effector"]["mass_kg"] is None
    assert cfg["end_effector"]["com_m"] == [0.0, 0.0, 0.0]
    assert "kind" not in cfg["end_effector"]


def test_missing_pose_skips_instead_of_guessing(monkeypatch):
    # 不依赖本机 hardware.yaml 的当前内容（test_a 只是本用例的示例键）
    monkeypatch.setitem(hw._cache, "config", {"arm": {}})
    with pytest.raises(ItemSkipped, match="test_a"):
        hw.pose("test_a", _Ctx())


def test_pose_returns_seven_floats_when_configured(monkeypatch):
    monkeypatch.setitem(hw._cache, "config", {"arm": {"test_a": [0] * 7}})
    assert hw.pose("test_a", _Ctx()) == [0.0] * 7


def test_resolve_arm_port_falls_back_when_missing(tmp_path):
    port = tmp_path / "tty"
    port.write_text("", encoding="utf-8")
    assert hw.resolve_arm_port(str(port)) == str(port)
    assert hw.resolve_arm_port(str(tmp_path / "missing")) == ""
    assert hw.resolve_arm_port("") == ""


def test_maintenance_actions_are_registered():
    from nexform_bench.maintenance import ACTIONS
    assert set(ACTIONS) == {"clear_faults", "reset"}


class _PayloadArm:
    def __init__(self):
        self.calls = []

    def set_payload(self, mass, com=(0.0, 0.0, 0.0)):
        self.calls.append((float(mass), tuple(float(v) for v in com)))


def test_apply_payload_writes_configured_values(monkeypatch):
    monkeypatch.setitem(hw._cache, "config", {
        "end_effector": {"mass_kg": 1.25, "com_m": [0.01, 0.02, 0.03]}})
    arm = _PayloadArm()
    hw.apply_payload(arm, _Ctx())
    assert arm.calls == [(1.25, (0.01, 0.02, 0.03))]


def test_apply_payload_skips_when_mass_is_empty(monkeypatch):
    monkeypatch.setitem(hw._cache, "config", {"end_effector": {}})
    arm = _PayloadArm()
    hw.apply_payload(arm, _Ctx())
    assert arm.calls == []


def test_apply_payload_rejects_out_of_range(monkeypatch):
    monkeypatch.setitem(hw._cache, "config", {
        "end_effector": {"mass_kg": -1}})
    with pytest.raises(RuntimeError, match="mass_kg"):
        hw.apply_payload(_PayloadArm(), _Ctx())

    monkeypatch.setitem(hw._cache, "config", {
        "end_effector": {"mass_kg": 1.0, "com_m": [0.0, 2.0, 0.0]}})
    with pytest.raises(RuntimeError, match="com_m"):
        hw.apply_payload(_PayloadArm(), _Ctx())
