# -*- coding: utf-8 -*-
"""故障页：运行中一屏回答「哪根轴、为什么、怎么办」。"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

from nexform_bench.app.main_window import MainWindow
from nexform_bench.config import load_config


def _event(*, reasons=None, joint_fault=0, n=7, mode=1,
           enabled=True, drop=0, flags=0, flag_names=None):
    return {
        "t": "arm_state",
        "online": True,
        "port": "/dev/fake-stm32",
        "n": n,
        "mode": mode,
        "mode_name": {6: "ESTOP", 1: "MOVE_J"}.get(mode, str(mode)),
        "enabled": enabled,
        "flags": flags,
        "flag_names": list(flag_names or []),
        "joint_fault": joint_fault,
        "fault_axes": [i for i in range(16) if joint_fault & (1 << i)],
        "fault_reason": list(reasons or []),
        "drop_hold_reason": drop,
        "fault_detail_available": True,
        "has_fault_detail": True,
    }


def _session():
    return SimpleNamespace(username="tester", display_name="产线演示账号",
                           token="t", is_admin=False)


def _window():
    cfg = load_config()
    cfg.items_allow = []
    cfg.fake = False
    window = MainWindow(cfg, _session(), None)
    return window


def test_no_fault_shows_green_summary(qt_app):
    window = _window()
    try:
        window.fault_page.update_event(_event())
        page = window.fault_page
        assert page.head.text() == "无故障"
        assert "已使能" in page.detail.text()
        assert page.table.rowCount() == 7
        assert page.table.item(0, 1).text() == "正常"
    finally:
        window.deleteLater()


def test_j4_fault_shows_axis_reason_and_action(qt_app):
    window = _window()
    try:
        reasons = [0, 0, 0, 1, 0, 0, 0]
        window.fault_page.update_event(
            _event(reasons=reasons, joint_fault=0x0008))
        page = window.fault_page
        assert "J4" in page.head.text()
        assert page.table.item(3, 1).text() == "断轴"
        assert page.table.item(3, 2).text()          # 原因文案非空
        assert page.table.item(0, 1).text() == "正常"
        assert "J4" in page.hist.toPlainText()
    finally:
        window.deleteLater()


def test_old_firmware_without_reason_is_not_blank(qt_app):
    window = _window()
    try:
        window.fault_page.update_event(
            _event(reasons=[], joint_fault=0x0008))
        page = window.fault_page
        assert page.table.item(3, 1).text() == "断轴"
        assert "原因不可知" in page.table.item(3, 2).text()
    finally:
        window.deleteLater()


def test_history_records_a_new_reason_once(qt_app):
    window = _window()
    try:
        event = _event(reasons=[0, 0, 0, 1, 0, 0, 0], joint_fault=0x0008)
        window.fault_page.update_event(event)
        window.fault_page.update_event(dict(event))
        text = window.fault_page.hist.toPlainText()
        assert text.count("J4") == 1
        window.fault_page.update_event(_event())
        assert "J4 故障解除" in window.fault_page.hist.toPlainText()
    finally:
        window.deleteLater()


def test_fault_cleared_then_relatched_is_a_new_event(qt_app):
    window = _window()
    try:
        fault = _event(reasons=[0, 0, 0, 1, 0, 0, 0], joint_fault=0x0008)
        window.fault_page.update_event(fault)
        window.fault_page.update_event(_event())
        window.fault_page.update_event(fault)
        text = window.fault_page.hist.toPlainText()
        assert text.count("J4 ") == 3       # 两次锁存 + 一次解除
    finally:
        window.deleteLater()


def test_drop_hold_reason_is_not_rendered_as_fault_reason(qt_app):
    window = _window()
    try:
        window.fault_page.update_event(_event(drop=2))
        detail = window.fault_page.detail.text()
        assert "电机自保护失能" in detail
        assert "软限位" not in detail
    finally:
        window.deleteLater()


def test_offline_keeps_last_fault_snapshot(qt_app):
    window = _window()
    try:
        window.fault_page.update_event(
            _event(reasons=[0, 0, 0, 1, 0, 0, 0], joint_fault=0x0008))
        window.fault_page.update_event({"t": "arm_state", "online": False,
                                        "port": "/dev/fake-stm32"})
        page = window.fault_page
        assert "J4" in page.head.text()              # 断开后仍保留最后一次故障
        assert "已断开" in page.detail.text()
    finally:
        window.deleteLater()


def test_run_start_clears_history(qt_app):
    window = _window()
    try:
        window.fault_page.add_event("旧事件")
        window.fault_page.start_run()
        assert window.fault_page.hist.toPlainText() == ""
        assert "等待机械臂状态" in window.fault_page.head.text()
    finally:
        window.deleteLater()


def test_fault_event_switches_to_fault_tab(qt_app):
    window = _window()
    try:
        assert window.tabs.widget(2) is window.fault_page
        window.fault_page.set_run_active(True)
        window._on_event(_event(reasons=[0, 0, 0, 1, 0, 0, 0],
                                joint_fault=0x0008))
        assert window.tabs.tabText(2) == "故障 ●"
        assert window.tabs.currentWidget() is window.fault_page
        # 故障解除后自动去掉标记
        window._on_event(_event())
        assert window.tabs.tabText(2) == "故障"
    finally:
        window.deleteLater()


def test_fault_controls_follow_busy_state(qt_app):
    window = _window()
    try:
        page = window.fault_page
        assert page.btn_clear.isEnabled()
        assert page.btn_snapshot.isEnabled()
        window._set_busy(True)
        assert not page.btn_clear.isEnabled()
        assert not page.btn_snapshot.isEnabled()
        window._set_busy(False)
        assert page.btn_clear.isEnabled()
        assert page.btn_snapshot.isEnabled()
    finally:
        window.deleteLater()


def _fake_litearm():
    path = Path(__file__).parent / "fakesdk" / "litearm.py"
    spec = importlib.util.spec_from_file_location("litearm", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_idle_snapshot_matches_run_event_shape(monkeypatch):
    """空闲「读取一次」与运行中 `arm_state` 用同一套字段。"""
    monkeypatch.setitem(sys.modules, "litearm", _fake_litearm())
    from nexform_bench.maintenance import read_snapshot

    payload = read_snapshot(port="/dev/fake-stm32")
    assert payload["t"] == "arm_state"
    assert payload["online"] is True
    assert payload["n"] == 7
    assert payload["fault_axes"] == []

    window = _window()
    try:
        window.fault_page.update_event(payload)
        assert window.fault_page.table.rowCount() == 7
        assert window.fault_page.head.text() == "无故障"
    finally:
        window.deleteLater()


def test_maintenance_action_returns_fault_snapshot(monkeypatch):
    monkeypatch.setitem(sys.modules, "litearm", _fake_litearm())
    from nexform_bench.maintenance import run_action

    info = run_action("clear_faults", port="/dev/fake-stm32")
    assert info["fault"]["t"] == "arm_state"
    assert info["fault"]["n"] == 7
    assert info["port"] == "/dev/fake-stm32"
