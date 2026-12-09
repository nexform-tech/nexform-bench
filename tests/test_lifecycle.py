# -*- coding: utf-8 -*-
"""运行前后置：开跑前激活、结束后擦除授权（用桩脚本，不碰硬件）。"""
from __future__ import annotations

import yaml

from item_fixtures import ends_by_id, run_with_fake_sdk
from nexform_bench.lifecycle import build_hooks


def _stub(path, marker, code=0):
    path.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$@\" > {marker}\n"
        f"exit {code}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _config(tmp_path, activate, erase):
    return {
        "activation": {
            "enabled": True, "script": str(activate),
            "host": str(tmp_path), "timeout_s": 20,
        },
        "erase": {
            "enabled": True, "script": str(erase),
            "host": str(tmp_path), "timeout_s": 20,
            "dfu_timeout_s": 15, "disable_if_enabled": True,
        },
    }


def test_hooks_are_off_without_config(tmp_path, monkeypatch):
    hw = tmp_path / "hardware.yaml"
    hw.write_text(yaml.safe_dump({"arm": {}}), encoding="utf-8")
    monkeypatch.setenv("NEXFORM_BENCH_HW_CONFIG", str(hw))
    assert build_hooks() == (None, None)


def test_hooks_skip_fake_and_dry_run(tmp_path, monkeypatch):
    activate = _stub(tmp_path / "activate.sh", tmp_path / "a.args")
    erase = _stub(tmp_path / "erase.sh", tmp_path / "e.args")
    hw = tmp_path / "hardware.yaml"
    hw.write_text(yaml.safe_dump(
        {"lifecycle": _config(tmp_path, activate, erase)}), encoding="utf-8")
    monkeypatch.setenv("NEXFORM_BENCH_HW_CONFIG", str(hw))
    assert build_hooks(fake=True) == (None, None)
    assert build_hooks(dry_run=True) == (None, None)
    pre, post = build_hooks()
    assert pre is not None and post is not None


def test_pre_and_post_pass_expected_args(tmp_path, monkeypatch):
    a_args = tmp_path / "activate.args"
    e_args = tmp_path / "erase.args"
    activate = _stub(tmp_path / "activate.sh", a_args)
    erase = _stub(tmp_path / "erase.sh", e_args)
    hw = tmp_path / "hardware.yaml"
    hw.write_text(yaml.safe_dump(
        {"lifecycle": _config(tmp_path, activate, erase)}), encoding="utf-8")
    monkeypatch.setenv("NEXFORM_BENCH_HW_CONFIG", str(hw))

    pre, post = build_hooks()
    events = []
    assert pre(events.append)["ok"] is True
    assert post(events.append)["ok"] is True

    act = a_args.read_text(encoding="utf-8").split()
    assert "--yes" in act and "--host" in act
    assert "--disable" not in act          # 激活默认不强行失能

    era = e_args.read_text(encoding="utf-8").split()
    assert "--yes" in era and "--host" in era
    assert "--disable" in era              # 擦除前必须失能
    assert "--timeout" in era


def test_run_aborts_when_activation_fails(tmp_path, env):
    env.pop("NEXFORM_BENCH_SKIP_LIFECYCLE", None)
    a_args = tmp_path / "activate.args"
    e_args = tmp_path / "erase.args"
    activate = _stub(tmp_path / "activate.sh", a_args, code=1)
    erase = _stub(tmp_path / "erase.sh", e_args)
    cfg = _config(tmp_path, activate, erase)

    proc, events, _log = run_with_fake_sdk(
        tmp_path, env, ["arm.pretest"],
        hardware_extra={"lifecycle": cfg})

    assert proc.returncode == 3, proc.stderr
    pre_end = [e for e in events if e.get("t") == "run_pre_end"]
    assert pre_end and pre_end[0]["ok"] is False
    end = ends_by_id(events)["arm.pretest"]
    assert end["status"] == "aborted"
    assert "前置激活失败" in end["detail"]
    # 激活没成功，不能顺手把板子里的授权擦掉
    assert not e_args.exists()
    run_end = [e for e in events if e.get("t") == "run_end"][0]
    assert run_end["ok"] is False and run_end["aborted"] is True


def test_post_erase_runs_after_items(tmp_path, env):
    env.pop("NEXFORM_BENCH_SKIP_LIFECYCLE", None)
    a_args = tmp_path / "activate.args"
    e_args = tmp_path / "erase.args"
    activate = _stub(tmp_path / "activate.sh", a_args)
    erase = _stub(tmp_path / "erase.sh", e_args)
    cfg = _config(tmp_path, activate, erase)

    proc, events, _log = run_with_fake_sdk(
        tmp_path, env, ["arm.pretest"],
        hardware_extra={"lifecycle": cfg})

    assert proc.returncode == 0, proc.stderr
    post_end = [e for e in events if e.get("t") == "run_post_end"]
    assert post_end and post_end[0]["ok"] is True
    assert e_args.exists()
    end = ends_by_id(events)["arm.pretest"]
    assert end["status"] == "pass"
    run_end = [e for e in events if e.get("t") == "run_end"][0]
    assert run_end["ok"] is True
    assert run_end["pre"]["ok"] is True
    assert run_end["post"]["ok"] is True
