# -*- coding: utf-8 -*-
"""机械臂状态采样：原因缓存、心跳、故障解除与事件字段契约。"""
from __future__ import annotations

import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
ITEMS = REPO / "items"
for path in (REPO / "src", ITEMS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from _common import bench_hw   # noqa: E402
from nexform_bench import maintenance   # noqa: E402


class _Msg:
    def __init__(self, value):
        self.value = value


class _Joint:
    q = dq = tau = t_mos = t_coil = 0.0
    err = 0


class _State:
    n = 7
    mode = 1
    mode_name = "MOVE_J"
    enabled = True
    flags = 0
    flag_names: list = []
    joints = [_Joint() for _ in range(7)]
    fault_detail_available = True

    def __init__(self, joint_fault=0, reasons=(), drop=0):
        self.joint_fault = joint_fault
        self.fault_reason = list(reasons)
        self.drop_hold_reason = drop


class _Detail:
    def __init__(self, reasons, drop=0):
        self.fault_tick = 1
        self.fault_cause = 0
        self.fault_reason = list(reasons)
        self.drop_hold_reason = drop


class _Arm:
    """1.12.3 行为：状态帧 reasons 恒空，原因只从 0x51 来。"""

    def __init__(self, states, details):
        self._states = list(states)
        self._details = list(details)
        self.queries = 0

    def _state(self):
        return self._states.pop(0) if len(self._states) > 1 else self._states[0]

    def get_state(self, refresh=False, timeout=0.3):
        return _Msg(self._state())

    def get_fault_detail(self, timeout=0.6):
        self.queries += 1
        detail = self._details.pop(0) if len(self._details) > 1 else self._details[0]
        return detail


def _sample(arm, times=1):
    out = []
    sampler = bench_hw._ArmStateSampler(arm, out.append, "/dev/fake")
    for _ in range(times):
        sampler.sample(force=True)
    return out


def test_fault_reason_survives_heartbeats_and_final_sample():
    """1.12.3 的状态帧不带原因；后续采样必须复用 0x51 查到的详情。"""
    reasons = [0, 0, 0, 1, 0, 0, 0]
    arm = _Arm([_State(0x0008)], [_Detail(reasons, drop=1)])
    events = _sample(arm, times=3)

    assert len(events) == 3
    for event in events:
        assert event["fault_reason"] == reasons
        assert event["drop_hold_reason"] == 1
        assert event["has_fault_detail"] is True
    assert arm.queries == 1                      # 位图没变只查一次


def test_detail_is_requeried_when_fault_bitmap_changes():
    arm = _Arm(
        [_State(0x0008), _State(0x0009)],
        [_Detail([0, 0, 0, 1, 0, 0, 0], drop=1),
         _Detail([0, 0, 0, 1, 0, 0, 5], drop=1)],
    )
    events = _sample(arm, times=2)
    assert events[0]["fault_reason"] == [0, 0, 0, 1, 0, 0, 0]
    assert events[1]["fault_reason"] == [0, 0, 0, 1, 0, 0, 5]
    assert arm.queries == 2


def test_fault_cleared_then_relatched_requeries():
    arm = _Arm(
        [_State(0x0008), _State(0), _State(0x0008)],
        [_Detail([0, 0, 0, 1, 0, 0, 0], drop=1)],
    )
    events = _sample(arm, times=3)
    assert events[0]["fault_reason"] == [0, 0, 0, 1, 0, 0, 0]
    assert events[1]["fault_axes"] == []
    assert events[2]["fault_reason"] == [0, 0, 0, 1, 0, 0, 0]
    assert arm.queries == 2                      # 解除后重新锁存要重查


def test_event_field_contract_matches_maintenance_snapshot():
    """子进程与上位机两份 payload 构造器字段必须一致（含 t 以外的全部键）。"""
    state = _State(0x0008, reasons=[0, 0, 0, 1, 0, 0, 0], drop=1)
    state.fault_detail_available = False
    child = bench_hw._status_fields(state, "/dev/fake")
    host = maintenance._state_payload(
        SimpleNamespace(), state, "/dev/fake")
    host.pop("t", None)
    assert set(child) == set(host)


def test_drop_hold_reason_uses_drop_enum():
    """DROP_R_* 与 FAULT_R_* 不是同一枚举：2 = 电机自保护失能，不是软限位。"""
    from nexform_bench.app.fault_page import _drop_text

    assert "CAN 反馈丢失" in _drop_text(1)
    text = _drop_text(2)
    assert "电机自保护失能" in text
    assert "软限位" not in text


def test_status_fields_without_detail_stays_serialisable():
    state = _State(0)
    fields = bench_hw._status_fields(state, "/dev/fake")
    assert fields["joint_fault"] == 0
    assert fields["fault_axes"] == []
    assert fields["has_fault_detail"] is False


def test_sampler_does_not_shadow_thread_internals():
    """3.12 的 `Thread.join()` 会调用 `self._stop()`；实例属性不能覆盖它。"""
    sampler = bench_hw._ArmStateSampler(object(), lambda _event: None, "")
    assert "_stop" not in vars(sampler)
    assert isinstance(sampler._stop_evt, threading.Event)


pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")
