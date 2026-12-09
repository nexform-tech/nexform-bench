from __future__ import annotations

import sys
from pathlib import Path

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


def test_hardware_config_loads():
    cfg = hw.load_config()
    assert cfg["arm"]["estop_joint"] == 1
    assert "gripper" not in cfg
    assert "hand" not in cfg
    assert cfg["end_effector"]["mass_kg"] is None
    assert cfg["end_effector"]["com_m"] == [0.0, 0.0, 0.0]
    assert "kind" not in cfg["end_effector"]


def test_missing_pose_skips_instead_of_guessing(monkeypatch):
    # 不依赖本机 hardware.yaml 的当前内容（真机上 test_a 已填）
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
