# -*- coding: utf-8 -*-
"""参数辨识：固件握手解析、SN 模板校验与输出路径解析。"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from nexform_bench.production import identify  # noqa: E402


def test_parse_probe_output_accepts_7j_firmware():
    output = "firmware: Litearm1.14.2-7J | n = 7\n"
    probe = identify.parse_probe_output(output, 0)
    assert probe.is_litearm
    assert probe.firmware == "Litearm1.14.2-7J"
    assert probe.joints == 7


def test_parse_probe_output_reports_handshake_failure():
    probe = identify.parse_probe_output("未找到 STM32 CDC 串口\n", 1)
    assert not probe.is_litearm
    assert "握手失败" in probe.detail


def _sn_template(keys=None):
    keys = keys or identify.SN_DYNAMICS_KEYS
    lines = []
    for index in range(identify.SN_BLOCK_COUNT):
        lines.append(f"link{index}:")
        lines.append("  dynamics_parameters:")
        for key in keys:
            lines.append(f"    {key}: 0.0")
    return "\n".join(lines) + "\n"


def test_validate_sn_template_accepts_seven_complete_blocks(tmp_path):
    path = tmp_path / "SN.yaml"
    path.write_text(_sn_template(), encoding="utf-8")
    assert identify.validate_sn_template(path) == []


def test_validate_sn_template_rejects_missing_key(tmp_path):
    path = tmp_path / "SN.yaml"
    path.write_text(_sn_template(identify.SN_DYNAMICS_KEYS[:-1]),
                    encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        identify.validate_sn_template(path)
    assert "缺少" in str(exc.value)


def test_run_identify_stop_terminates_process():
    ctx = SimpleNamespace(info=lambda *_a: None, warn=lambda *_a: None)

    def should_stop():
        raise RuntimeError("stop requested")

    with pytest.raises(RuntimeError):
        identify.run_identify(
            ctx, Path(sys.executable),
            ["-c", "print('line', flush=True); import time; time.sleep(5)"],
            should_stop=should_stop)


def test_resolve_destination(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    auto_file, auto_named = identify.resolve_destination("")
    assert auto_named
    assert auto_file.parent == tmp_path / "ident_result"
    assert auto_file.name.startswith("SN_") and auto_file.suffix == ".yaml"

    explicit, auto_named = identify.resolve_destination("out.yaml")
    assert not auto_named
    assert explicit.name == "out.yaml"

    directory, auto_named = identify.resolve_destination("outdir/")
    assert auto_named
    assert directory.parent.name == "outdir"
