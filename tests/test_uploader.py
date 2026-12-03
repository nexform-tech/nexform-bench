# -*- coding: utf-8 -*-
"""上传队列：断网重试、无效令牌永久失败、重新排队。"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from nexform_bench.config import load_config
from nexform_bench.ledger import store
from nexform_bench.mock_auth_server import MockAuthServer
from nexform_bench.server.client import ServerClient
from nexform_bench.server.outbox import Outbox, STATUS_PENDING, STATUS_PERMANENT
from nexform_bench.server.uploader import OutboxUploader

REPO = Path(__file__).resolve().parents[1]


def _enqueue(outbox, cid="c1", token="t"):
    return outbox.enqueue(
        client_log_id=cid, test_session_token=token,
        metadata={"clientLogId": cid}, gz_bytes=b"not-really-gzip",
        tester="tester")


def _entry(outbox, cid="c1"):
    return json.loads(outbox.entry_path(cid).read_text(encoding="utf-8"))


def test_network_error_schedules_retry(tmp_path):
    cfg = load_config()
    cfg.retry_base_s = 1.0
    cfg.retry_max_s = 2.0
    cfg.retry_jitter = 0.0
    client = ServerClient("http://127.0.0.1:1", timeout=0.5)
    outbox = Outbox(tmp_path / "outbox")
    uploader = OutboxUploader(client, outbox, cfg)

    entry = _enqueue(outbox)
    uploader._process(entry)

    after = _entry(outbox)
    assert after["status"] == STATUS_PENDING
    assert after["attempts"] == 1
    assert after["nextAt"] > 0
    assert outbox.counts() == (1, 0)


def test_invalid_session_is_permanent_then_requeue(tmp_path):
    server = MockAuthServer(REPO / "server" / "users.json",
                            tmp_path / "uploads", "127.0.0.1", 0)
    server.start()
    try:
        client = ServerClient(server.url, timeout=3)
        session = client.login("tester", "litearm123")
        _ = session
        outbox = Outbox(tmp_path / "outbox")
        cfg = load_config()
        uploader = OutboxUploader(client, outbox, cfg)

        entry = _enqueue(outbox, cid="c2", token="definitely-invalid")
        uploader._process(entry)

        after = _entry(outbox, "c2")
        assert after["status"] == STATUS_PERMANENT
        assert outbox.counts() == (0, 1)

        assert outbox.requeue_permanent() == 1
        assert _entry(outbox, "c2")["status"] == STATUS_PENDING
        assert outbox.counts() == (1, 0)
    finally:
        server.stop()


def test_success_removes_entry_and_payload(tmp_path):
    server = MockAuthServer(REPO / "server" / "users.json",
                            tmp_path / "uploads", "127.0.0.1", 0)
    server.start()
    try:
        client = ServerClient(server.url, timeout=3)
        session = client.login("tester", "litearm123")
        test_session = client.create_test_session(
            session.token, str(uuid.uuid4()), "bench-01", "bench.run")

        outbox = Outbox(tmp_path / "outbox")
        cfg = load_config()
        cfg.host_id = "bench-01"
        uploader = OutboxUploader(client, outbox, cfg)

        # 用真正的 gzip + 完整 metadata，走一次成功上传。
        from nexform_bench.ledger import store
        from nexform_bench.server.payloads import build_metadata

        events = tmp_path / "events.jsonl"
        events.write_text('{"t":"log","text":"hi"}\n', encoding="utf-8")
        gz, sha, gz_bytes, raw_bytes = store.gzip_file(events)
        record = {
            "run_id": "r1", "product_model": "LiteArm",
            "device_serial": "unknown", "software_version": "0.1.0",
            "started_at": "2026-11-29T10:00:00+08:00",
            "ended_at": "2026-11-29T10:00:01+08:00",
            "result": "pass",
        }
        cid = str(uuid.uuid4())
        metadata = build_metadata(
            cfg=cfg, session=session, test_session=test_session,
            client_log_id=cid, record=record, test_item="bench.run",
            gz_sha256=sha, gz_bytes=gz_bytes, raw_bytes=raw_bytes)
        outbox.enqueue(client_log_id=cid,
                       test_session_token=test_session.test_session_token,
                       metadata=metadata, gz_bytes=gz, tester="tester")

        uploader._process(_entry(outbox, cid))

        assert not outbox.entry_path(cid).exists()
        assert not outbox.payload_path(cid).exists()
        assert outbox.counts() == (0, 0)
    finally:
        server.stop()


def test_migrates_legacy_client_log_ids(tmp_path):
    """旧版本把本地 run_id 当 clientLogId；升级后必须换成 UUID。"""
    outbox = Outbox(tmp_path / "outbox")
    legacy = "20261203-093709-2ead"
    outbox.enqueue(
        client_log_id=legacy, test_session_token="t",
        metadata={
            "clientLogId": legacy,
            "resultPayload": {"run_id": legacy, "client_log_id": legacy},
        },
        gz_bytes=b"payload", tester="tester")

    assert outbox.migrate_client_ids() == 1
    assert not outbox.entry_path(legacy).exists()
    assert not outbox.payload_path(legacy).exists()

    entries = outbox._entries()
    assert len(entries) == 1
    entry = entries[0]
    cid = entry["clientLogId"]
    assert store.is_client_log_id(cid)
    assert outbox.entry_path(cid).is_file()
    assert outbox.payload_path(cid).read_bytes() == b"payload"
    assert entry["metadata"]["clientLogId"] == cid
    assert entry["metadata"]["resultPayload"]["client_log_id"] == cid
    assert entry["metadata"]["resultPayload"]["run_id"] == legacy
    # 已是 UUID 的条目不再改动。
    assert outbox.migrate_client_ids() == 0
