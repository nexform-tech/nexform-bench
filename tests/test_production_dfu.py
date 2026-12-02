# -*- coding: utf-8 -*-
"""DFU 擦除：udev 规则判据与擦除忙时长闸（不碰真实 USB）。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from nexform_bench.production import dfu  # noqa: E402


def test_logical_rules_join_continuations():
    text = (
        '# comment\n'
        'SUBSYSTEM=="usb", ATTR{idVendor}=="0483", \\\n'
        '  ATTR{idProduct}=="df11", MODE="0666"\n'
    )
    rules = list(dfu._logical_rules(text))
    assert rules == ['SUBSYSTEM=="usb", ATTR{idVendor}=="0483", '
                     'ATTR{idProduct}=="df11", MODE="0666"']


def test_rule_grants_access():
    assert dfu._rule_grants_access('MODE="0666"')
    assert dfu._rule_grants_access('TAG+="uaccess"')
    assert not dfu._rule_grants_access('MODE="0644"')
    assert not dfu._rule_grants_access('SUBSYSTEM=="usb"')


def _fake_session(monkeypatch, busy_seconds):
    session = object.__new__(dfu.DfuDevice)
    session.set_address = lambda addr: None
    session.erase_sector_at = lambda addr: None
    session.upload_supported = lambda: False
    values = iter([0.0, busy_seconds])
    monkeypatch.setattr(dfu.time, "perf_counter", lambda: next(values))
    return session


def test_erase_rejects_fake_erase_with_short_busy_time(monkeypatch):
    session = _fake_session(monkeypatch, 0.011)
    with pytest.raises(dfu.DfuError) as exc:
        session.erase_sector_verified(dfu.LICENSE_SECTOR_START)
    assert "判定为没擦" in str(exc.value)


def test_erase_accepts_real_busy_time(monkeypatch):
    notes = []
    session = _fake_session(monkeypatch, 1.865)
    session.erase_sector_verified(dfu.LICENSE_SECTOR_START, note=notes.append)
    assert notes and "忙时长下界通过" in notes[0]
