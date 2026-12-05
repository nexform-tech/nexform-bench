# -*- coding: utf-8 -*-
"""上传队列：断网留在 pending、成功删除、4xx 移到 failed、失败可重排。"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from nexform_bench.config import load_config
from nexform_bench.ledger import store
from nexform_bench.mock_auth_server import MockAuthServer
from nexform_bench.server.client import ApiError, ServerClient
from nexform_bench.server.outbox import Outbox
from nexform_bench.server.payloads import build_metadata
from nexform_bench.server.uploader import OutboxUploader

REPO = Path(__file__).resolve().parents[1]


def _entry(cid):
    return {"clientLogId": cid, "testItem": "bench.run",
            "metadata": {"clientLogId": cid, "testItem": "bench.run"}}


def _uploader(tmp_path, client, cfg, token="t"):
    outbox = Outbox(tmp_path / "outbox")
    return outbox, OutboxUploader(client, outbox, cfg, token)


def test_network_error_keeps_entry_for_retry(tmp_path):
    cfg = load_config()
    outbox, uploader = _uploader(
        tmp_path, ServerClient("http://127.0.0.1:1", timeout=0.5), cfg)
    cid = str(uuid.uuid4())
    outbox.enqueue(client_log_id=cid, metadata=_entry(cid), gz_bytes=b"x")

    uploader._send(outbox.pending()[0])

    assert outbox.counts() == (1, 0)
    entry = outbox.pending()[0]
    assert entry["lastError"]
    assert outbox.payload_path(cid).is_file()
    # 会话 ID 必须固定：重传时服务端要返回同一个会话，幂等才算数。
    sid = entry["clientSessionId"]
    assert sid
    uploader._send(entry)
    assert outbox.pending()[0]["clientSessionId"] == sid


def test_success_removes_entry_and_payload(tmp_path):
    server = MockAuthServer(REPO / "server" / "users.json",
                            tmp_path / "uploads", "127.0.0.1", 0)
    server.start()
    try:
        client = ServerClient(server.url, timeout=3)
        session = client.login("tester", "litearm123")
        cfg = load_config()
        cfg.host_id = "bench-01"
        outbox, uploader = _uploader(tmp_path, client, cfg, session.token)

        events = tmp_path / "events.jsonl"
        events.write_text('{"t":"log","text":"hi"}\n', encoding="utf-8")
        gz, sha, gz_bytes, raw_bytes = store.gzip_file(events)
        cid = str(uuid.uuid4())
        record = {
            "run_id": "r1", "product_model": "LiteArm",
            "device_serial": "SN-1", "software_version": "0.4.0",
            "started_at": "2026-11-29T10:00:00+08:00",
            "ended_at": "2026-11-29T10:00:01+08:00",
            "result": "pass",
        }
        metadata = build_metadata(
            cfg=cfg, session=session, client_log_id=cid, record=record,
            test_item="bench.run", gz_sha256=sha,
            gz_bytes=gz_bytes, raw_bytes=raw_bytes)
        outbox.enqueue(client_log_id=cid, metadata=metadata, gz_bytes=gz)

        uploader._send(outbox.pending()[0])

        assert outbox.counts() == (0, 0)
        assert not outbox.entry_path(cid).exists()
        assert not outbox.payload_path(cid).exists()
        assert any(p.is_file() for p in (tmp_path / "uploads").rglob("*"))
    finally:
        server.stop()


def test_permanent_error_moves_to_failed_then_requeue(tmp_path, monkeypatch):
    cfg = load_config()
    client = ServerClient("http://127.0.0.1:1", timeout=0.5)
    outbox, uploader = _uploader(tmp_path, client, cfg)
    cid = str(uuid.uuid4())
    outbox.enqueue(client_log_id=cid, metadata=_entry(cid), gz_bytes=b"x")

    def _reject(*_args, **_kwargs):
        raise ApiError("模型未注册", 422, "permanent")

    monkeypatch.setattr(client, "create_test_session", _reject)
    uploader._send(outbox.pending()[0])

    assert outbox.counts() == (0, 1)
    assert outbox.failed()[0]["lastError"] == "模型未注册"
    assert outbox.failed()[0]["metadata"]["testItem"] == "bench.run"
    assert outbox.requeue_failed() == 1
    assert outbox.counts() == (1, 0)


def test_legacy_entries_move_into_pending_or_failed(tmp_path):
    root = tmp_path / "outbox"
    root.mkdir()
    for cid, status in (("a" * 8, "pending"), ("b" * 8, "permanent")):
        (root / f"{cid}.json").write_text(json.dumps({
            "clientLogId": cid, "status": status, "attempts": 2,
            "testSessionToken": "secret", "metadata": {"clientLogId": cid},
        }), encoding="utf-8")
        (root / f"{cid}.jsonl.gz").write_bytes(b"payload")

    outbox = Outbox(root)

    assert [e["clientLogId"] for e in outbox.pending()] == ["a" * 8]
    assert [e["clientLogId"] for e in outbox.failed()] == ["b" * 8]
    assert "testSessionToken" not in outbox.pending()[0]
