# -*- coding: utf-8 -*-
"""产线配置解析：占位符、https、URL 归一化。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from nexform_bench.production import config  # noqa: E402


def _doc(**activation):
    base = {
        "url": "https://example.test",
        "consent": {"granted": True, "text_version": "draft-4"},
        "contact": {
            "name": "测试员",
            "phone": "13800000000",
            "organization": "NexForm",
            "wechatId": "",
            "email": "tester@example.com",
            "region": "杭州",
            "industry": "",
            "purpose": "",
        },
    }
    base.update(activation)
    return {"activation": base}


def test_parse_config_normalizes_url_and_defaults():
    parsed = config.parse_production_config(_doc(
        url="https://example.test/api/v1/license/"))
    assert parsed.activation_url == "https://example.test"
    assert parsed.consent_text_version == "draft-4"
    assert parsed.diagnostics["studio"] == "nexform-bench"


def test_parse_config_rejects_placeholder_and_http():
    with pytest.raises(config.ProductionConfigError):
        config.parse_production_config(_doc(contact={
            "name": "REPLACE_ME", "phone": "13800000000",
            "organization": "NexForm", "email": "tester@example.com",
            "region": "杭州"}))
    with pytest.raises(config.ProductionConfigError):
        config.parse_production_config(_doc(url="http://example.test"))


def test_parse_config_requires_consent_version():
    with pytest.raises(config.ProductionConfigError):
        config.parse_production_config(_doc(
            consent={"granted": True, "text_version": "draft-1"}))


def test_parse_config_without_activation_is_allowed_for_flash():
    parsed = config.parse_production_config({
        "flash": {"target": "stm32h723xx"},
    })
    assert parsed.contact == {}
    assert parsed.flash["target"] == "stm32h723xx"
