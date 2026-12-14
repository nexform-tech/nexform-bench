from __future__ import annotations

import json
import os
import time
from pathlib import Path


from nexform_bench.app.main_window import MainWindow
from nexform_bench.config import load_config
from nexform_bench.ledger import store
from nexform_bench.mock_auth_server import MockAuthServer
from nexform_bench.server.client import ServerClient
from nexform_bench.server.outbox import Outbox
from nexform_bench.server.uploader import OutboxUploader

REPO = Path(__file__).resolve().parents[1]
ITEMS = REPO / "items"
FIXTURE_ITEMS = REPO / "tests" / "fixtures" / "items"


def _pump(app, predicate, timeout=45.0, label="条件"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    raise TimeoutError(f"等待{label}超时")


def test_full_run_then_upload(qt_app, tmp_path, monkeypatch):
    # 这是框架 demo 项，不碰硬件；别让运行前后置去找真实板子。
    monkeypatch.setenv("NEXFORM_BENCH_SKIP_LIFECYCLE", "1")
    server = MockAuthServer(REPO / "server" / "users.json",
                            tmp_path / "uploads", "127.0.0.1", 0)
    server.start()
    try:
        client = ServerClient(server.url, timeout=5)
        session = client.login("tester", "litearm123")

        cfg = load_config()
        cfg.items_allow = []
        cfg.fake = False          # 不短路，让测试项走完整逻辑（假 SDK）
        cfg.host_id = "bench-e2e"
        cfg.logs_dir = tmp_path / "logs"
        cfg.outbox_dir = tmp_path / "outbox"
        cfg.items_dirs = [FIXTURE_ITEMS]

        outbox = Outbox(cfg.outbox_dir)
        uploader = OutboxUploader(client, outbox, cfg, session.token)
        uploader.start()
        try:
            window = MainWindow(cfg, session, client,
                                uploader=uploader, outbox=outbox, fake=True)
            window.ask_start_confirmation = False
            window.serial_edit.setText("SN-E2E")
            window.checked = {"demo.hello", "demo.finalizer"}
            window._render_table()
            # 开始测试只跑当前 Tab 页；这两个都在 demo 页。
            window.item_tabs.setCurrentWidget(window.item_tables["demo"])
            window._on_start()

            _pump(qt_app, lambda: window._run_done, label="运行结束")
            assert window.run_dir is not None
            record = json.loads(
                (window.run_dir / "run.json").read_text(encoding="utf-8"))
            assert record["result"] == "pass"
            assert record["device_serial"] == "SN-E2E"
            assert record["item_ids"] == ["demo.hello", "demo.finalizer"]
            assert record["scripts"][0].endswith("010_hello.py")
            # 上传 ID 必须是 UUID（服务端契约），与本地 run_id 解耦。
            assert record["client_log_id"] != record["run_id"]
            assert store.is_client_log_id(record["client_log_id"])
            assert (window.run_dir / "items" /
                    "00_demo.hello.log").is_file()

            _pump(qt_app, lambda: outbox.counts() == (0, 0)
                  and not list(outbox.root.glob("*.json")),
                  label="上传完成")
            uploaded = list((tmp_path / "uploads").rglob("*"))
            assert any(p.is_file() for p in uploaded), "服务端没有收到上传"
        finally:
            uploader.request_stop()
            uploader.wait(3000)
    finally:
        server.stop()


def test_gui_full_run_with_fake_sdk(qt_app, tmp_path, monkeypatch):
    """界面 → 子进程 → 假 SDK → 台账 → 上传，整条链路跑真实测试项。"""
    import yaml

    from item_fixtures import CRITERIA, FAKE_SDK, HARDWARE, REAL_ITEMS, TOOL_SRC

    hw_config = tmp_path / "hardware.yaml"
    hw_config.write_text(yaml.safe_dump(HARDWARE, allow_unicode=True),
                         encoding="utf-8")
    criteria = tmp_path / "criteria.yaml"
    criteria.write_text(yaml.safe_dump(CRITERIA, allow_unicode=True),
                        encoding="utf-8")
    monkeypatch.setenv("NEXFORM_BENCH_SDK_PATHS",
                       os.pathsep.join([str(FAKE_SDK), str(TOOL_SRC)]))
    monkeypatch.setenv("NEXFORM_BENCH_HW_CONFIG", str(hw_config))
    monkeypatch.setenv("NEXFORM_BENCH_CRITERIA_FILE", str(criteria))
    monkeypatch.setenv("NEXFORM_BENCH_AUTO_CONFIRM", "1")

    server = MockAuthServer(REPO / "server" / "users.json",
                            tmp_path / "uploads", "127.0.0.1", 0)
    server.start()
    try:
        client = ServerClient(server.url, timeout=5)
        session = client.login("tester", "litearm123")

        cfg = load_config()
        cfg.items_allow = []
        cfg.fake = False          # 不短路，让测试项走完整逻辑（假 SDK）
        cfg.host_id = "bench-e2e"
        cfg.logs_dir = tmp_path / "logs"
        cfg.outbox_dir = tmp_path / "outbox"
        cfg.items_dirs = [ITEMS]

        outbox = Outbox(cfg.outbox_dir)
        uploader = OutboxUploader(client, outbox, cfg, session.token)
        uploader.start()
        try:
            window = MainWindow(cfg, session, client,
                                uploader=uploader, outbox=outbox, fake=False)
            window.ask_start_confirmation = False
            window.serial_edit.setText("SN-E2E-ARM")
            # 开始测试只跑当前 Tab 页；这里验证整臂页。
            arm_ids = [i for i in REAL_ITEMS if window._group_of(i) == "arm"]
            window.checked = set(arm_ids)
            window._render_table()
            window.item_tabs.setCurrentWidget(window.item_tables["arm"])
            start_ids = window._start_ids()
            window._on_start()

            _pump(qt_app, lambda: window._run_done, timeout=90, label="运行结束")
            record = json.loads(
                (window.run_dir / "run.json").read_text(encoding="utf-8"))
            assert record["result"] == "pass"
            assert record["device_serial"] == "SN-E2E-ARM"
            # 整轮只有配置里的一个 testItem；会话与上传共用该值。
            assert record["test_item"] == "arm.full.bare"
            assert len(record["items"]) == len(start_ids)
            statuses = {item["status"] for item in record["items"]}
            assert statuses <= {"pass", "skip"}, statuses

            _pump(qt_app, lambda: outbox.counts() == (0, 0)
                  and not list(outbox.root.glob("*.json")),
                  timeout=30, label="上传完成")
        finally:
            uploader.request_stop()
            uploader.wait(3000)
    finally:
        server.stop()
