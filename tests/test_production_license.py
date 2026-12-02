# -*- coding: utf-8 -*-
"""激活凭据解析、注册表单与激活服务客户端。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from nexform_bench.production import license as lic  # noqa: E402


def _valid_license(**overrides):
    doc = {
        "format": 1,
        "uid": "00" * 12,
        "cust_id": 1042,
        "issued": 20260920,
        "flags": 0,
        "mac": "11" * 16,
    }
    doc.update(overrides)
    return doc


def _valid_contact(**overrides):
    doc = {
        "name": "测试员",
        "phone": "13800000000",
        "organization": "NexForm",
        "wechatId": "",
        "email": "tester@example.com",
        "region": "杭州",
        "industry": "",
        "purpose": "",
    }
    doc.update(overrides)
    return doc


def test_parse_license_accepts_valid_document():
    parsed = lic.parse_license(_valid_license(), expected_uid="00" * 12)
    assert parsed["uid"] == "00" * 12
    assert parsed["cust_id"] == 1042
    assert parsed["mac"] == bytes.fromhex("11" * 16)


def test_parse_license_rejects_unknown_format_and_flags():
    with pytest.raises(lic.LicenseFileError) as exc:
        lic.parse_license(_valid_license(format=2))
    assert exc.value.reason == "unsupported_format"

    with pytest.raises(lic.LicenseFileError) as exc:
        lic.parse_license(_valid_license(flags=0b10))
    assert "flags 只允许 bit0" in str(exc.value)


def test_parse_license_rejects_missing_field_and_uid_mismatch():
    doc = _valid_license()
    doc.pop("mac")
    with pytest.raises(lic.LicenseFileError):
        lic.parse_license(doc)
    with pytest.raises(lic.LicenseFileError) as exc:
        lic.parse_license(_valid_license(), expected_uid="ff" * 12)
    assert exc.value.reason == "uid_mismatch"


def test_validate_contact_and_build_request():
    contact = lic.validate_contact(_valid_contact())
    assert contact["phone"] == "13800000000"

    with pytest.raises(lic.ActivationError):
        lic.validate_contact(_valid_contact(phone="123"))

    payload = {
        "uid": "00" * 12,
        "contact": _valid_contact(),
        "consent": {"granted": True},
        "diagnostics": {"sdk": "litearm-python"},
    }
    request = lic.build_request(payload)
    assert request["uid"] == "00" * 12
    assert request["consent"]["text_version"] == lic.CONSENT_TEXT_VERSION
    assert request["diagnostics"]["sdk"] == "litearm-python"


def test_build_request_requires_consent():
    with pytest.raises(lic.ActivationError) as exc:
        lic.build_request({"uid": "00" * 12, "contact": _valid_contact()})
    assert exc.value.reason == "consent_required"


def test_request_license_uses_injected_transport():
    calls = []

    def post(url, payload, timeout):
        calls.append((url, payload, timeout))
        return 200, json.dumps(_valid_license()).encode("utf-8")

    request = lic.build_request({
        "uid": "00" * 12,
        "contact": _valid_contact(),
        "consent": {"granted": True},
    })
    credential = lic.request_license("https://example.test", request,
                                     post=post, expected_uid="00" * 12)
    assert credential["cust_id"] == 1042
    assert calls[0][0] == "https://example.test/api/v1/license"


def test_request_license_maps_service_error():
    def post(url, payload, timeout):
        return 429, json.dumps(
            {"error": {"code": "rate_limited", "message": "too many"}}).encode()

    with pytest.raises(lic.ActivationError) as exc:
        lic.request_license("https://example.test", {}, post=post)
    assert exc.value.reason == "rate_limited"
