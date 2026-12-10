from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from nexform_bench.app import run_settings as rs


BASE = {
    "arm": {"port": "", "speed": 0.2},
    "end_effector": {"mass_kg": None, "com_m": [0.0, 0.0, 0.0]},
    "identify": {"tool": "items/arm/10_identify"},
}


def test_merge_sets_speed_and_payload_without_mutating_base():
    out = rs.merge_hardware(BASE, {
        "speed": 0.45, "payload_enabled": True,
        "mass": 1.25, "com": [0.01, -0.02, 0.03]})

    assert out["arm"]["speed"] == pytest.approx(0.45)
    assert out["end_effector"]["mass_kg"] == pytest.approx(1.25)
    assert out["end_effector"]["com_m"] == pytest.approx([0.01, -0.02, 0.03])
    # 未涉及的段原样保留，调用方的字典不被修改
    assert out["identify"]["tool"] == "items/arm/10_identify"
    assert BASE["arm"]["speed"] == 0.2
    assert BASE["end_effector"]["mass_kg"] is None


def test_disabled_payload_writes_null():
    out = rs.merge_hardware(BASE, {
        "speed": 0.2, "payload_enabled": False,
        "mass": 3.0, "com": [0.1, 0.1, 0.1]})

    assert out["end_effector"]["mass_kg"] is None


@pytest.mark.parametrize("settings, needle", [
    ({"speed": 0.0, "payload_enabled": False}, "运动速度"),
    ({"speed": 1.5, "payload_enabled": False}, "运动速度"),
    ({"speed": 0.2, "payload_enabled": True, "mass": -0.1}, "末端质量"),
    ({"speed": 0.2, "payload_enabled": True, "mass": 21}, "末端质量"),
    ({"speed": 0.2, "payload_enabled": True, "mass": 1,
      "com": [1.5, 0, 0]}, "质心"),
])
def test_out_of_range_values_are_rejected(settings, needle):
    with pytest.raises(ValueError, match=needle):
        rs.merge_hardware(BASE, settings)


def test_write_runtime_hardware_round_trip(tmp_path):
    base = tmp_path / "hardware.yaml"
    base.write_text(yaml.safe_dump(BASE, allow_unicode=True), encoding="utf-8")

    out = rs.write_runtime_hardware(
        base, tmp_path / "run" / "hardware.yaml",
        {"speed": 0.35, "payload_enabled": True,
         "mass": 2.5, "com": [0.0, -0.1, 0.2]})

    assert out == tmp_path / "run" / "hardware.yaml"
    loaded = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert loaded["arm"]["speed"] == pytest.approx(0.35)
    assert loaded["end_effector"]["mass_kg"] == pytest.approx(2.5)
    assert loaded["end_effector"]["com_m"] == pytest.approx([0.0, -0.1, 0.2])


def test_ui_settings_round_trip(tmp_path):
    path = rs.save_ui_settings(tmp_path, {
        "speed": 0.4, "payload_enabled": True,
        "mass": 1.0, "com": [0.0, 0.0, 0.05]})

    assert path.is_file()
    assert rs.read_ui_settings(tmp_path) == {
        "version": rs.SETTINGS_VERSION, "speed": 0.4,
        "payload_enabled": True, "mass": 1.0, "com": [0.0, 0.0, 0.05]}


def test_corrupt_ui_settings_is_ignored(tmp_path):
    (tmp_path / "var").mkdir()
    (tmp_path / "var" / rs.UI_SETTINGS_NAME).write_text("{", encoding="utf-8")
    assert rs.read_ui_settings(tmp_path) == {}


def test_run_client_passes_hardware_config_to_child(qt_app, tmp_path,
                                                    monkeypatch):
    """界面参数必须经 NEXFORM_BENCH_HW_CONFIG 传给子进程。"""
    from nexform_bench.app import run_client

    captured = {}

    class FakeProcess:
        NotRunning = 0
        SeparateChannels = 0

        def __init__(self, parent=None):
            self.env = None
            self.args = None

        def setProcessChannelMode(self, mode):
            pass

        def setProcessEnvironment(self, env):
            self.env = env

        def __getattr__(self, name):
            if (name.startswith("readyRead")
                    or name in ("finished", "errorOccurred")):
                return SimpleNamespace(connect=lambda *_a: None)
            raise AttributeError(name)

        def start(self, program, args):
            self.args = [program, *args]
            captured["env"] = self.env

        def waitForStarted(self, _timeout):
            return True

    monkeypatch.setattr(run_client, "QProcess", FakeProcess)
    cfg = SimpleNamespace(items_dirs=[], default_item_timeout_s=600,
                          root=tmp_path)
    hw = tmp_path / "run" / "hardware.yaml"
    hw.parent.mkdir(parents=True)
    hw.write_text("arm:\n  speed: 0.4\n", encoding="utf-8")

    client = run_client.RunClient(cfg)
    client.start(run_id="r1", item_ids=["arm.home"],
                 log_dir=tmp_path / "log", hardware_config=hw)

    env = captured["env"]
    assert env.value("NEXFORM_BENCH_HW_CONFIG") == str(hw)
