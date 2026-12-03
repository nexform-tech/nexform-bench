# -*- coding: utf-8 -*-
"""产线配置解析：只保留 flash / identify 两段。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
for path in (REPO / "src", REPO / "items"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from _common.production import config  # noqa: E402


def test_parse_config_keeps_flash_and_identify():
    parsed = config.parse_production_config({
        "flash": {"target": "stm32h723xx", "frequency": "400k"},
        "identify": {"bin_dir": "/opt/ident"},
        "activation": {"url": "https://legacy.example"},
    })
    assert parsed.flash["target"] == "stm32h723xx"
    assert parsed.identify["bin_dir"] == "/opt/ident"


def test_parse_config_tolerates_missing_sections():
    parsed = config.parse_production_config({})
    assert parsed.flash == {}
    assert parsed.identify == {}


def test_parse_config_rejects_non_mapping():
    with pytest.raises(config.ProductionConfigError):
        config.parse_production_config(["not", "a", "mapping"])


def test_load_tool_config_falls_back_when_file_is_broken(tmp_path, monkeypatch):
    path = tmp_path / "production.yaml"
    path.write_text("- not a mapping\n", encoding="utf-8")
    monkeypatch.setenv(config.ENV_CONFIG, str(path))
    warnings = []
    parsed = config.load_tool_config(
        type("Ctx", (), {"warn": lambda self, text: warnings.append(text)})())
    assert parsed.flash == {}
    assert warnings and "产线配置不可用" in warnings[0]
