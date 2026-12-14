from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from nexform_bench import activation as act
from nexform_bench import lifecycle
from nexform_bench import production_config as pc

REPO = Path(__file__).resolve().parents[1]

UID = "aa" * 12
LICENSE = {"format": 1, "uid": UID, "cust_id": 1042, "issued": 20261013,
           "flags": 0, "mac": "00" * 16}

CONTACT = {"name": "张三", "phone": "13800138000", "organization": "NexForm",
           "wechatId": "", "email": "zhangsan@example.com", "region": "浙江",
           "industry": "", "purpose": ""}


# ── 凭据与请求 ────────────────────────────────────────────────────────────
def test_parse_license_ok():
    lic = act.parse_license(LICENSE, expected_uid=UID)
    assert lic["cust_id"] == 1042
    assert lic["uid"] == UID


def test_parse_license_rejects_other_uid():
    with pytest.raises(act.LicenseFileError, match="这份凭据"):
        act.parse_license(LICENSE, expected_uid="bb" * 12)


def test_validate_contact_rejects_bad_phone():
    bad = dict(CONTACT, phone="12345")
    with pytest.raises(act.ActivationError, match="phone"):
        act.validate_contact(bad)


def test_request_license_surfaces_service_reason():
    def post(_url, _payload, _timeout):
        return 404, json.dumps(
            {"error": {"code": "not_found", "message": "未预置该 UID"}}).encode()

    with pytest.raises(act.ActivationError) as caught:
        act.request_license("https://act.example", {}, post=post,
                            expected_uid=UID)
    assert caught.value.reason == "not_found"


# ── production.yaml ──────────────────────────────────────────────────────
def test_production_example_is_rejected_until_filled():
    text = (REPO / "config" / "production.yaml.example").read_text(encoding="utf-8")
    with pytest.raises(pc.ProductionConfigError, match="REPLACE_ME"):
        pc.parse_production_config(yaml.safe_load(text))


def test_production_config_normalizes_url(tmp_path):
    path = tmp_path / "production.yaml"
    path.write_text(yaml.safe_dump({"activation": {
        "url": "https://act.example/api/v1/license",
        "consent": {"granted": True, "text_version": "draft-4"},
        "contact": CONTACT,
    }}, allow_unicode=True), encoding="utf-8")

    cfg = pc.load_production_config(path)
    assert cfg.activation_url == "https://act.example"
    assert cfg.contact["name"] == "张三"


def test_embedded_production_config_is_valid():
    cfg = pc.embedded_production_config()
    assert cfg.activation_url == act.PRODUCTION_ACTIVATION_URL
    assert cfg.consent_text_version == act.CONSENT_TEXT_VERSION
    assert act.validate_contact(dict(cfg.contact)) == cfg.contact


def test_load_production_config_falls_back_to_embedded(monkeypatch):
    monkeypatch.delenv(pc.ENV_CONFIG, raising=False)
    monkeypatch.setattr(pc, "_field_config_file", lambda: None)

    cfg = pc.load_production_config()

    assert cfg.contact["name"] == act.EMBEDDED_CONTACT["name"]
    assert cfg.activation_url == act.PRODUCTION_ACTIVATION_URL


def test_explicit_missing_config_still_fails(tmp_path):
    with pytest.raises(pc.ProductionConfigError, match="找不到"):
        pc.load_production_config(tmp_path / "missing.yaml")


# ── 设备侧流程 ────────────────────────────────────────────────────────────
class _Info:
    def __init__(self, activated=False, enabled=False):
        self.state = 1 if activated else 0
        self.state_name = "activated" if activated else "not_activated"
        self.uid = bytes.fromhex(UID)
        self.cust_id = 1042 if activated else 0
        self.issued = 20261013 if activated else 0
        self.flags = 0

    @property
    def activated(self):
        return self.state != 0

    @property
    def uid_hex(self):
        return self.uid.hex()


class _State:
    def __init__(self, enabled=False):
        self.enabled = enabled


class _Arm:
    def __init__(self, *, activated=False, enabled=False):
        self.info = _Info(activated=activated)
        self.enabled = enabled
        self.writes = []
        self.closed = False

    def connect(self):
        return self

    def license(self, timeout=1.0):
        return self.info

    def get_state(self, refresh=False, timeout=1.0):
        return SimpleNamespace(value=_State(self.enabled))

    def activate(self, *, cust_id, issued, flags, mac, timeout=2.0):
        self.writes.append((cust_id, issued, flags, bytes(mac)))
        self.info = _Info(activated=True)

    def disable(self):
        self.enabled = False

    def close(self):
        self.closed = True


def _fake_sdk(arm):
    return SimpleNamespace(find_cdc_port=lambda: "/dev/fake-arm",
                           Arm=lambda port: arm)


def _license_file(tmp_path):
    path = tmp_path / "lic.json"
    path.write_text(json.dumps(LICENSE), encoding="utf-8")
    return path


def test_run_activation_writes_and_verifies(tmp_path, monkeypatch):
    arm = _Arm()
    monkeypatch.setattr(act, "_import_litearm", lambda _paths: _fake_sdk(arm))

    result = act.run_activation(license_file=_license_file(tmp_path))

    assert result["ok"] is True
    assert result["port"] == "/dev/fake-arm"
    assert arm.writes == [(1042, 20261013, 0, bytes(16))]
    assert arm.closed is True


def test_run_activation_skips_when_already_active(tmp_path, monkeypatch):
    arm = _Arm(activated=True)
    monkeypatch.setattr(act, "_import_litearm", lambda _paths: _fake_sdk(arm))

    result = act.run_activation(license_file=_license_file(tmp_path))

    assert result["ok"] is True
    assert arm.writes == []


def test_run_activation_refuses_enabled_arm(tmp_path, monkeypatch):
    arm = _Arm(enabled=True)
    monkeypatch.setattr(act, "_import_litearm", lambda _paths: _fake_sdk(arm))

    result = act.run_activation(license_file=_license_file(tmp_path))

    assert result["ok"] is False
    assert result["reason"] == "enabled"
    assert arm.writes == []


def test_run_activation_cloud_uses_production_config(tmp_path, monkeypatch):
    arm = _Arm()
    monkeypatch.setattr(act, "_import_litearm", lambda _paths: _fake_sdk(arm))
    config = tmp_path / "production.yaml"
    config.write_text(yaml.safe_dump({"activation": {
        "url": "https://act.example",
        "consent": {"granted": True, "text_version": "draft-4"},
        "contact": CONTACT,
    }}, allow_unicode=True), encoding="utf-8")
    monkeypatch.setattr(
        act, "request_license",
        lambda url, request, **_kw: act.parse_license(
            dict(LICENSE, uid=request["uid"])))

    result = act.run_activation(config_path=config)

    assert result["ok"] is True
    assert result["uid"] == UID
    assert arm.writes


# ── 运行前置钩子走进程内 ──────────────────────────────────────────────────
def test_lifecycle_activation_hook_runs_in_process(monkeypatch):
    called = {}

    def fake_run(**kwargs):
        called.update(kwargs)
        return {"ok": True, "detail": "激活完成", "port": "/dev/fake"}

    monkeypatch.setattr(act, "run_activation", fake_run)
    config = {
        "arm": {"port": "/dev/configured"},
        "sdk_paths": ["sdk/litearm-python/src"],
        "lifecycle": {"activation": {"enabled": True, "script": ""}},
    }
    pre, post = lifecycle.build_hooks(config=config)
    assert pre is not None and post is None

    events = []
    result = pre(events.append)

    assert result["ok"] is True
    assert called["port"] == "/dev/configured"
    assert called["sdk_paths"] == ["sdk/litearm-python/src"]
    assert any("激活" in str(e.get("text", "")) for e in events)
