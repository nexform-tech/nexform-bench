from __future__ import annotations

from types import SimpleNamespace

import pytest

from nexform_bench import erase
from nexform_bench import lifecycle

UID = "cc" * 12


class _Info:
    def __init__(self, activated=True):
        self.state = 1 if activated else 0
        self.state_name = "activated" if activated else "not_activated"
        self.uid_hex = UID
        self.cust_id = 1042 if activated else 0
        self.issued = 20261111 if activated else 0
        self.flags = 0

    @property
    def activated(self):
        return self.state != 0


class _State:
    def __init__(self, enabled=False):
        self.enabled = enabled


class _Arm:
    def __init__(self, *, activated=True, enabled=False):
        self.info = _Info(activated)
        self.enabled = enabled
        self.entered = False
        self.closed = False

    def connect(self):
        return self

    def license(self, timeout=1.0):
        return self.info

    def get_state(self, refresh=False, timeout=1.0):
        return SimpleNamespace(value=_State(self.enabled))

    def disable(self):
        self.enabled = False

    def enter_dfu(self):
        self.entered = True

    def close(self):
        self.closed = True


class _Session:
    def __init__(self):
        self.erased = []
        self.left = False

    def erase_sector_verified(self, addr, note=None):
        self.erased.append(addr)

    def leave(self, reset=True):
        self.left = True


def _fake_sdk(arm):
    return SimpleNamespace(find_cdc_port=lambda: "/dev/fake-arm",
                           Arm=lambda port: arm)


@pytest.fixture
def wired(monkeypatch):
    arm = _Arm()
    session = _Session()
    monkeypatch.setattr(erase, "_import_litearm", lambda _paths: _fake_sdk(arm))
    monkeypatch.setattr(erase, "preflight_dfu_access", lambda: "")
    monkeypatch.setattr(erase, "_wait_dfu", lambda _timeout, _log: session)
    monkeypatch.setattr(erase, "_reconnect_license",
                        lambda _litearm, timeout_s, log: ("/dev/fake-arm",
                                                          _Info(False)))
    return arm, session


def test_run_erase_erases_sector6_and_verifies(wired):
    arm, session = wired

    result = erase.run_erase()

    assert result["ok"] is True
    assert arm.entered is True
    assert session.erased == [erase.LICENSE_SECTOR_START]
    assert session.left is True
    assert result["state"] == 0


def test_run_erase_refuses_enabled_arm(wired):
    arm, session = wired
    arm.enabled = True

    result = erase.run_erase(disable_if_enabled=False)

    assert result["ok"] is False
    assert result["reason"] == "enabled"
    assert arm.entered is False
    assert session.erased == []


def test_run_erase_disables_when_allowed(wired):
    arm, session = wired
    arm.enabled = True

    result = erase.run_erase(disable_if_enabled=True)

    assert result["ok"] is True
    assert arm.entered is True
    assert session.erased


def test_run_erase_stops_before_dfu_without_access(wired, monkeypatch):
    arm, session = wired
    monkeypatch.setattr(erase, "preflight_dfu_access",
                        lambda: "缺少 udev 权限")

    result = erase.run_erase()

    assert result["ok"] is False
    assert result["reason"] == "dfu_access"
    assert arm.entered is False


def test_run_erase_leaves_dfu_when_erase_fails(wired, monkeypatch):
    _arm, session = wired

    def boom(_addr, note=None):
        raise RuntimeError("擦除失败")

    monkeypatch.setattr(session, "erase_sector_verified", boom)

    result = erase.run_erase()

    assert result["ok"] is False
    assert session.left is True


def test_lifecycle_erase_hook_runs_in_process(monkeypatch):
    called = {}

    def fake_run(**kwargs):
        called.update(kwargs)
        return {"ok": True, "detail": "擦除完成", "port": "/dev/fake"}

    monkeypatch.setattr(erase, "run_erase", fake_run)
    config = {
        "arm": {"port": "/dev/configured"},
        "sdk_paths": ["sdk/litearm-python/src"],
        "lifecycle": {"erase": {"enabled": True, "script": "",
                                "dfu_timeout_s": 30,
                                "disable_if_enabled": True}},
    }
    pre, post = lifecycle.build_hooks(config=config)
    assert pre is None and post is not None

    events = []
    result = post(events.append)

    assert result["ok"] is True
    assert called["port"] == "/dev/configured"
    assert called["dfu_timeout_s"] == 30
    assert called["disable_if_enabled"] is True
