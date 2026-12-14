# -*- coding: utf-8 -*-
"""主窗口数值输入分支：确认发 float，取消发 None。"""
from __future__ import annotations

from PyQt5.QtWidgets import QInputDialog, QWidget

from nexform_bench.app.main_window import MainWindow


class _Recorder:
    def __init__(self):
        self.sent = []

    def send(self, message):
        self.sent.append(message)


def _ask(monkeypatch, result):
    monkeypatch.setattr(QInputDialog, "getDouble",
                        staticmethod(lambda *args, **kwargs: result))
    host = QWidget()
    host.run_client = _Recorder()
    MainWindow._handle_ask(host, {
        "kind": "number", "ask_id": "ask-7", "item": "arm.repeat",
        "question": "第 1/5 轮千分表读数（mm）", "default": 0.0,
        "minimum": -1.0, "maximum": 1.0, "decimals": 3,
    })
    return host.run_client.sent


def test_number_ask_sends_float(qt_app, monkeypatch):
    sent = _ask(monkeypatch, (0.125, True))
    assert sent == [{"t": "answer", "ask_id": "ask-7", "value": 0.125}]


def test_number_ask_cancel_sends_none(qt_app, monkeypatch):
    sent = _ask(monkeypatch, (0.0, False))
    assert sent == [{"t": "answer", "ask_id": "ask-7", "value": None}]
