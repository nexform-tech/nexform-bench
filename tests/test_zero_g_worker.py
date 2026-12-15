from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

import nexform_bench.app.main_window as mw


class _Ctx:
    def __init__(self, arm):
        self.arm = arm

    def __enter__(self):
        self.arm.zero_g_entered = True
        return self.arm

    def __exit__(self, *_exc):
        self.arm.zero_g_entered = False
        return False


class _FakeArm:
    def __init__(self, *, enabled=False, gravity=(0.0, 0.0, -9.81)):
        self.enabled = enabled
        self.gravity = gravity
        self.zero_g_entered = False
        self.estop = False
        self.closed = False

    def connect(self):
        return self

    def get_ff_scalar(self, item, sub=0, timeout=1.0):
        assert int(item) == 6
        return SimpleNamespace(value=self.gravity[int(sub)])

    def get_state(self, refresh=False, timeout=1.0):
        return SimpleNamespace(value=SimpleNamespace(enabled=self.enabled))

    def enable(self, attempts=12):
        self.enabled = True

    def zero_g(self, period=0.05):
        return _Ctx(self)

    def emergency_stop(self):
        self.estop = True
        self.enabled = False

    def close(self):
        self.closed = True


def _fake_sdk(arm):
    return SimpleNamespace(find_cdc_port=lambda: "/dev/fake-arm",
                           Arm=lambda port: arm)


def _cfg(gravity=(0.0, 0.0, -9.81)):
    return {"arm": {"port": "", "gravity": list(gravity), "gravity_tol": 0.5}}


def _start(qt_app, worker):
    started, failed, stopped = [], [], []
    worker.sig_started.connect(started.append)
    worker.sig_failed.connect(failed.append)
    worker.sig_stopped.connect(stopped.append)
    worker.start()
    deadline = time.monotonic() + 5.0
    while not started and not failed and time.monotonic() < deadline:
        qt_app.processEvents()
        time.sleep(0.01)
    qt_app.processEvents()
    return started, failed, stopped


def test_worker_enables_and_enters_zero_g(qt_app, monkeypatch):
    arm = _FakeArm(enabled=False)
    monkeypatch.setattr(mw, "_zero_g_sdk",
                        lambda: (_fake_sdk(arm), _cfg()))
    worker = mw.ZeroGWorker()
    started, failed, stopped = _start(qt_app, worker)

    assert failed == []
    assert started == ["/dev/fake-arm"]
    assert arm.enabled is True
    assert arm.zero_g_entered is True

    worker.request_stop()
    assert worker.wait(5000)
    qt_app.processEvents()

    assert stopped == ["退出"]
    assert arm.zero_g_entered is False
    assert arm.closed is True


def test_worker_refuses_wrong_installation_direction(qt_app, monkeypatch):
    arm = _FakeArm(gravity=(0.0, 0.0, -9.81))
    monkeypatch.setattr(mw, "_zero_g_sdk",
                        lambda: (_fake_sdk(arm), _cfg((0.0, 9.81, 0.0))))
    worker = mw.ZeroGWorker()
    started, failed, _stopped = _start(qt_app, worker)

    assert started == []
    assert failed and "重力向量" in failed[0]
    assert arm.zero_g_entered is False
    assert arm.closed is True


def test_worker_estop_inside_zero_g(qt_app, monkeypatch):
    arm = _FakeArm(enabled=True)
    monkeypatch.setattr(mw, "_zero_g_sdk",
                        lambda: (_fake_sdk(arm), _cfg()))
    worker = mw.ZeroGWorker()
    started, failed, stopped = _start(qt_app, worker)
    assert started and not failed

    worker.estop()
    assert worker.wait(5000)
    qt_app.processEvents()

    assert stopped == ["急停"]
    assert arm.estop is True
    assert arm.zero_g_entered is False
