# -*- coding: utf-8 -*-
"""界面生命周期压测：运行中停止/急停/关窗、闸门失败、连续两轮。"""
from __future__ import annotations

import json
from pathlib import Path

from PyQt5.QtWidgets import QMessageBox

from conftest import pump
from nexform_bench.app.main_window import MainWindow
from nexform_bench.config import load_config
from nexform_bench.ledger import store
from nexform_bench.mock_auth_server import MockAuthServer
from nexform_bench.server.client import ServerClient
from nexform_bench.server.outbox import Outbox
from nexform_bench.server.uploader import OutboxUploader

REPO = Path(__file__).resolve().parents[1]
ITEMS = REPO / "tests" / "fixtures" / "items"
USERS = REPO / "server" / "users.json"




def _make_window(tmp_path, *, checked, retries=1, stop_server=False):
    server = MockAuthServer(USERS, tmp_path / "uploads", "127.0.0.1", 0)
    server.start()
    client = ServerClient(server.url, timeout=3)
    session = client.login("tester", "litearm123")
    if stop_server:
        server.stop()

    cfg = load_config()
    cfg.items_allow = []
    cfg.fake = True
    cfg.host_id = "bench-test"
    cfg.logs_dir = tmp_path / "logs"
    cfg.outbox_dir = tmp_path / "outbox"
    cfg.items_dirs = [ITEMS]
    cfg.session_retry_attempts = retries

    outbox = Outbox(cfg.outbox_dir)
    uploader = OutboxUploader(client, outbox, cfg)
    uploader.start()
    window = MainWindow(cfg, session, client,
                        uploader=uploader, outbox=outbox, fake=True)
    window.ask_start_confirmation = False
    window.serial_edit.setText("SN-LIFECYCLE")
    window.checked = set(checked)
    window._render_table()
    if checked:
        # 开始测试只跑当前 Tab 页：切到被勾选项所在的目录页。
        group = window._group_of(next(iter(checked)))
        if group in window.item_tables:
            window.item_tabs.setCurrentWidget(window.item_tables[group])
    return window, uploader, server, cfg


def _teardown(window, uploader, server):
    runner = window.run_client
    if runner is not None and runner.running():
        runner.estop()
        if not runner.wait(3000):
            runner.terminate()
            runner.wait(1000)
    window._busy = False
    window._closing = True
    if window.console is not None:
        try:
            window.console.close()
        except OSError:
            pass
        window.console = None
    uploader.request_stop()
    uploader.wait(3000)
    server.stop()
    window.deleteLater()


def _wait_running(app, window, item_id, timeout=25):
    pump(app, lambda: window.status.get(item_id, ("",))[0] == "running",
         timeout, "测试项开始")
    pump(app, lambda: window.run_client is not None, timeout, "运行器就绪")


def test_stop_while_running(qt_app, tmp_path):
    window, uploader, server, _cfg = _make_window(
        tmp_path, checked={"demo.simulated_motion"})
    try:
        window._on_start()
        _wait_running(qt_app, window, "demo.simulated_motion")
        window._on_stop()
        pump(qt_app, lambda: window._run_done, 30, "运行结束")

        record = json.loads(
            (window.run_dir / "run.json").read_text(encoding="utf-8"))
        assert record["result"] == "aborted"
        assert record["items"][0]["status"] == "fail"
    finally:
        _teardown(window, uploader, server)


def test_estop_while_running(qt_app, tmp_path):
    window, uploader, server, _cfg = _make_window(
        tmp_path, checked={"demo.simulated_motion"})
    try:
        window._on_start()
        _wait_running(qt_app, window, "demo.simulated_motion")
        window._on_estop()
        pump(qt_app, lambda: window._run_done, 30, "运行结束")

        record = json.loads(
            (window.run_dir / "run.json").read_text(encoding="utf-8"))
        assert record["result"] == "aborted"
    finally:
        _teardown(window, uploader, server)


def test_close_window_while_running(qt_app, tmp_path, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *args, **kwargs: QMessageBox.Yes))
    window, uploader, server, _cfg = _make_window(
        tmp_path, checked={"demo.simulated_motion"})
    try:
        window._on_start()
        _wait_running(qt_app, window, "demo.simulated_motion")
        window.close()
        pump(qt_app, lambda: not window._busy, 20, "退出完成")

        assert (window.run_dir / "run.json").is_file()
        record = json.loads(
            (window.run_dir / "run.json").read_text(encoding="utf-8"))
        assert record["result"] == "aborted"
    finally:
        _teardown(window, uploader, server)


def test_session_gate_failure_does_not_stick_busy(qt_app, tmp_path,
                                                  monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "critical",
                        staticmethod(lambda *args, **kwargs: shown.append(args)))
    window, uploader, server, _cfg = _make_window(
        tmp_path, checked={"demo.hello"}, retries=1, stop_server=True)
    try:
        window._on_start()
        pump(qt_app, lambda: not window._busy, 20, "闸门失败")
        assert window.run_client is None
        assert shown, "应弹出无法开始测试的提示"
    finally:
        _teardown(window, uploader, server)


def test_two_runs_in_a_row(qt_app, tmp_path):
    window, uploader, server, cfg = _make_window(
        tmp_path, checked={"demo.hello"})
    try:
        window._on_start()
        pump(qt_app, lambda: window._run_done, 30, "第一轮结束")
        first = window.run_id

        window._on_start()
        pump(qt_app, lambda: window._run_done and window.run_id != first,
             30, "第二轮结束")

        rows = store.read_index(cfg)
        assert len(rows) == 2
        assert rows[0]["run_id"] != rows[1]["run_id"]
    finally:
        _teardown(window, uploader, server)
