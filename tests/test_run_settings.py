from __future__ import annotations

from types import SimpleNamespace

import pytest
import yaml

from nexform_bench.app import run_settings as rs


BASE = {
    "arm": {"port": "", "speed": 0.2, "trajectory_speed": 1.0},
    "end_effector": {"mass_kg": None, "com_m": [0.0, 0.0, 0.0]},
    "identify": {"tool": "items/arm/10_identify"},
}


def test_merge_sets_speed_and_payload_without_mutating_base():
    out = rs.merge_hardware(BASE, {
        "speed": 0.45, "trajectory_speed": 0.75, "payload_enabled": True,
        "mass": 1.25, "com": [0.01, -0.02, 0.03]})

    assert out["arm"]["speed"] == pytest.approx(0.45)
    assert out["arm"]["trajectory_speed"] == pytest.approx(0.75)
    assert out["end_effector"]["mass_kg"] == pytest.approx(1.25)
    assert out["end_effector"]["com_m"] == pytest.approx([0.01, -0.02, 0.03])
    # 未涉及的段原样保留，调用方的字典不被修改
    assert out["identify"]["tool"] == "items/arm/10_identify"
    assert BASE["arm"]["speed"] == 0.2
    assert BASE["arm"]["trajectory_speed"] == 1.0
    assert BASE["end_effector"]["mass_kg"] is None


def test_trajectory_speed_defaults_to_one():
    values = rs.normalize_settings({"speed": 0.2})
    assert values["trajectory_speed"] == pytest.approx(1.0)


def test_trajectory_speed_zero_means_hardware_max():
    values = rs.normalize_settings({"speed": 0.2, "trajectory_speed": 0.0})
    assert values["trajectory_speed"] == pytest.approx(0.0)


def test_trajectory_speed_accepts_faster_than_realtime():
    values = rs.normalize_settings({"speed": 0.2, "trajectory_speed": 20.0})
    assert values["trajectory_speed"] == pytest.approx(20.0)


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
    ({"speed": 0.2, "trajectory_speed": -0.1,
      "payload_enabled": False}, "轨迹回放速度"),
    ({"speed": 0.2, "trajectory_speed": 25.0,
      "payload_enabled": False}, "轨迹回放速度"),
])
def test_out_of_range_values_are_rejected(settings, needle):
    with pytest.raises(ValueError, match=needle):
        rs.merge_hardware(BASE, settings)


def test_write_runtime_hardware_round_trip(tmp_path):
    base = tmp_path / "hardware.yaml"
    base.write_text(yaml.safe_dump(BASE, allow_unicode=True), encoding="utf-8")

    out = rs.write_runtime_hardware(
        base, tmp_path / "run" / "hardware.yaml",
        {"speed": 0.35, "trajectory_speed": 0.6, "payload_enabled": True,
         "mass": 2.5, "com": [0.0, -0.1, 0.2]})

    assert out == tmp_path / "run" / "hardware.yaml"
    loaded = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert loaded["arm"]["speed"] == pytest.approx(0.35)
    assert loaded["arm"]["trajectory_speed"] == pytest.approx(0.6)
    assert loaded["end_effector"]["mass_kg"] == pytest.approx(2.5)
    assert loaded["end_effector"]["com_m"] == pytest.approx([0.0, -0.1, 0.2])


def test_merge_criteria_sets_repeat_hold_and_keeps_others():
    base = {"arm.repeat": {"rounds": 5, "max_range_mm": 0.5},
            "arm.aging": {"duration_s": 60}}
    out = rs.merge_criteria(base, {"repeat_hold_s": 12.0})

    assert out["arm.repeat"]["hold_s"] == pytest.approx(12.0)
    assert out["arm.repeat"]["rounds"] == 5
    assert out["arm.aging"]["duration_s"] == 60
    assert "hold_s" not in base["arm.repeat"]


def test_write_runtime_criteria_round_trip(tmp_path):
    base = tmp_path / "criteria.yaml"
    base.write_text(yaml.safe_dump({"arm.repeat": {"rounds": 3}}),
                    encoding="utf-8")

    out = rs.write_runtime_criteria(
        base, tmp_path / "run" / "criteria.yaml", {"repeat_hold_s": 9.5})

    loaded = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert loaded["arm.repeat"] == {"rounds": 3, "hold_s": 9.5}


def test_repeat_hold_out_of_range_is_rejected():
    with pytest.raises(ValueError, match="停稳"):
        rs.merge_criteria({}, {"repeat_hold_s": 0.1})
    with pytest.raises(ValueError, match="停稳"):
        rs.merge_criteria({}, {"repeat_hold_s": 121})


def test_dxl_bluetooth_is_normalized_and_merged():
    out = rs.merge_hardware(BASE, {
        "speed": 0.2, "payload_enabled": False,
        "dxl_bluetooth": "49:f9:e5:ca:db:88"})

    assert out["dxl"]["bluetooth"] == "49:F9:E5:CA:DB:88"


def test_dxl_bluetooth_empty_means_no_bluetooth():
    values = rs.normalize_settings({"speed": 0.2, "dxl_bluetooth": ""})
    assert values["dxl_bluetooth"] == ""


def test_dxl_bluetooth_rejects_bad_mac():
    with pytest.raises(ValueError, match="蓝牙地址"):
        rs.normalize_settings({"speed": 0.2, "dxl_bluetooth": "not-a-mac"})


def test_merge_keeps_base_bluetooth_when_not_provided():
    base = dict(BASE, dxl={"bluetooth": "AA:BB:CC:DD:EE:FF"})
    out = rs.merge_hardware(base, {"speed": 0.2})

    assert out["dxl"]["bluetooth"] == "AA:BB:CC:DD:EE:FF"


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
            captured["args"] = [program, *args]

        def waitForStarted(self, _timeout):
            return True

    monkeypatch.setattr(run_client, "QProcess", FakeProcess)
    cfg = SimpleNamespace(items_dirs=[], default_item_timeout_s=600,
                          root=tmp_path)
    hw = tmp_path / "run" / "hardware.yaml"
    hw.parent.mkdir(parents=True)
    hw.write_text("arm:\n  speed: 0.4\n", encoding="utf-8")
    criteria = tmp_path / "run" / "criteria.yaml"
    criteria.write_text("arm.repeat:\n  hold_s: 12\n", encoding="utf-8")

    client = run_client.RunClient(cfg)
    client.start(run_id="r1", item_ids=["arm.home"],
                 log_dir=tmp_path / "log", hardware_config=hw,
                 criteria_file=criteria)

    env = captured["env"]
    assert env.value("NEXFORM_BENCH_HW_CONFIG") == str(hw)
    args = captured["args"]
    assert args[args.index("--criteria-file") + 1] == str(criteria)
