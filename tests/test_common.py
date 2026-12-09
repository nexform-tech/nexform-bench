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
    assert "end_effector" not in cfg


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
