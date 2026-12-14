# -*- coding: utf-8 -*-
"""DXL360S 蓝牙状态模块：地址规范化、设备列表解析与无 RFCOMM 时的报错。"""
from __future__ import annotations

import pytest

from nexform_bench.app import bluetooth_status as bt


def test_normalize_mac_uppercases_and_accepts_empty():
    assert bt.normalize_mac("49:f9:e5:ca:db:88") == "49:F9:E5:CA:DB:88"
    assert bt.normalize_mac("") == ""


@pytest.mark.parametrize("value", ["not-a-mac", "49:F9:E5:CA:DB", "x" * 17])
def test_normalize_mac_rejects_bad_values(value):
    with pytest.raises(bt.BluetoothError, match="蓝牙地址"):
        bt.normalize_mac(value)


def test_parse_devices_keeps_name():
    text = ("Device 49:F9:E5:CA:DB:88 360S40CF\n"
            "Device AA:BB:CC:DD:EE:FF\n")
    assert bt.parse_devices(text) == [
        {"mac": "49:F9:E5:CA:DB:88", "name": "360S40CF"},
        {"mac": "AA:BB:CC:DD:EE:FF", "name": ""},
    ]


def test_parse_devices_ignores_controller_and_noise():
    assert bt.parse_devices(
        "Controller 00:11:22:33:44:55 bench\nDevice bad\n") == []


def test_probe_without_rfcomm_is_an_error(monkeypatch):
    monkeypatch.setattr(
        bt, "rfcomm_capability", lambda: (False, "当前解释器不支持蓝牙 RFCOMM"))

    result = bt.probe("49:F9:E5:CA:DB:88")

    assert result["ok"] is False
    assert result["level"] == "error"
    assert "RFCOMM" in result["text"]


def test_probe_with_empty_address_is_a_warning():
    result = bt.probe("")

    assert result["ok"] is False
    assert result["level"] == "warn"
