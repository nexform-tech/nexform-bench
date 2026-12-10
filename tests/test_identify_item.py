from __future__ import annotations

import shlex
from pathlib import Path

import yaml

from conftest import run_child

REPO = Path(__file__).resolve().parents[1]
ITEMS = REPO / "items"
FAKE_SDK = REPO / "tests" / "fakesdk"

STUB = """#!/bin/sh
out=""
while [ $# -gt 0 ]; do
  case "$1" in
    --output) out="$2"; shift 2 ;;
    *) shift ;;
  esac
done
if [ -n "$out" ]; then
  mkdir -p "$out"
  cp {template} "$out/SN_test.yaml"
fi
echo "stub identify done"
exit 0
"""


def _sn_yaml(path: Path) -> None:
    joints = []
    for i in range(7):
        joints.append({"dynamics_parameters": {
            "m": 1.0, "cmx": 0.001 * i, "cmy": 0.0, "cmz": 0.0,
            "ixx": 0.01, "ixy": 0.0, "ixz": 0.0,
            "iyy": 0.01, "iyz": 0.0, "izz": 0.01,
            "fv": 0.1, "fc0": 0.2, "fc1": -0.2, "jm": 0.001,
        }})
    path.write_text(yaml.safe_dump(
        {"robot_group": {"robot": [{"joint": joints}]}}), encoding="utf-8")


def _files(tmp_path, *, tool, safe_pose=True):
    identify = {"tool": str(tool)}
    if safe_pose:
        identify["safe_pose"] = [0.0] * 7
        identify["safe_speed"] = 0.05
    hw = tmp_path / "hardware.yaml"
    hw.write_text(yaml.safe_dump({
        "identify": identify, "arm": {"port": ""}}),
        encoding="utf-8")
    criteria = tmp_path / "criteria.yaml"
    criteria.write_text(yaml.safe_dump({
        "arm.identify": {"confirm": False}}), encoding="utf-8")
    return hw, criteria


def _env(env, hw, criteria):
    env["NEXFORM_BENCH_HW_CONFIG"] = str(hw)
    env["NEXFORM_BENCH_SDK_PATHS"] = str(FAKE_SDK)
    return ["--criteria-file", str(criteria)]


def test_identify_writes_model_and_persists(tmp_path, env):
    template = tmp_path / "sn.yaml"
    _sn_yaml(template)
    tool = tmp_path / "10_identify"
    tool.write_text(STUB.replace("{template}", shlex.quote(str(template))),
                    encoding="utf-8")
    tool.chmod(0o755)
    hw, criteria = _files(tmp_path, tool=tool)

    log_dir = tmp_path / "run"
    proc, events = run_child(log_dir, [ITEMS], ["arm.identify"], env,
                             *_env(env, hw, criteria), timeout=60)

    assert proc.returncode == 0, proc.stderr
    end = [e for e in events if e.get("t") == "item_end"][0]
    assert end["status"] == "pass", end
    assert end["data"]["model_written"] is True
    assert end["data"]["persisted"] is True
    assert (log_dir / "identify" / "SN_test.yaml").is_file()
    params = [e for e in events if e.get("t") == "identify_params"]
    assert len(params) == 1, "辨识参数应随事件日志上传"
    assert len(params[0]["bodies"]) == 7
    assert len(params[0]["friction"]["fv"]) == 7
    assert len(params[0]["jm"]) == 7
    text = (log_dir / "items" / "00_arm.identify.log").read_text(encoding="utf-8")
    assert "读回" in text
    assert "save_params()" in text


def test_identify_output_is_absolute_under_relative_run_dir(tmp_path, env):
    """工具子进程的 cwd 是 items/arm/：--output 必须绝对，否则结果写飞。"""
    template = tmp_path / "sn.yaml"
    _sn_yaml(template)
    tool = tmp_path / "10_identify"
    tool.write_text(STUB.replace("{template}", shlex.quote(str(template))),
                    encoding="utf-8")
    tool.chmod(0o755)
    hw, criteria = _files(tmp_path, tool=tool)

    log_dir = Path("run")            # 相对 cwd（子进程 cwd = tmp_path）
    proc, events = run_child(log_dir, [ITEMS], ["arm.identify"], env,
                             *_env(env, hw, criteria), timeout=60,
                             cwd=tmp_path)

    assert proc.returncode == 0, proc.stderr
    end = [e for e in events if e.get("t") == "item_end"][0]
    assert end["status"] == "pass", end
    assert (tmp_path / "run" / "identify" / "SN_test.yaml").is_file()


def test_identify_refuses_write_without_safe_pose(tmp_path, env):
    """没有安全位姿时，绝不失能写模型/固化 Flash。"""
    template = tmp_path / "sn.yaml"
    _sn_yaml(template)
    tool = tmp_path / "10_identify"
    tool.write_text(STUB.replace("{template}", shlex.quote(str(template))),
                    encoding="utf-8")
    tool.chmod(0o755)
    hw, criteria = _files(tmp_path, tool=tool, safe_pose=False)

    log_dir = tmp_path / "run"
    proc, events = run_child(log_dir, [ITEMS], ["arm.identify"], env,
                             *_env(env, hw, criteria), timeout=60)

    assert proc.returncode == 0, proc.stderr
    end = [e for e in events if e.get("t") == "item_end"][0]
    assert end["status"] == "fail", end
    assert "safe_pose" in end["detail"]
    text = (log_dir / "items" / "00_arm.identify.log").read_text(encoding="utf-8")
    assert "模型已提交" not in text
    assert "save_params()" not in text


def test_identify_without_tool_is_skipped(tmp_path, env):
    hw, criteria = _files(tmp_path, tool="")

    log_dir = tmp_path / "run"
    proc, events = run_child(log_dir, [ITEMS], ["arm.identify"], env,
                             *_env(env, hw, criteria), timeout=60)

    assert proc.returncode == 0, proc.stderr
    assert [e for e in events if e.get("t") == "item_end"][0]["status"] == "skip"
