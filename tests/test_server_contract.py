from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from nexform_bench.config import load_config
from nexform_bench.ledger import store
from nexform_bench.mock_auth_server import MockAuthServer
from nexform_bench.server.client import ApiError, ServerClient
from nexform_bench.server.payloads import build_metadata

REPO = Path(__file__).resolve().parents[1]


def test_login_create_session_and_upload(tmp_path):
    server = MockAuthServer(REPO / "server" / "users.json", tmp_path / "uploads",
                            "127.0.0.1", 0)
    server.start()
    try:
        client = ServerClient(server.url, timeout=5)
        session = client.login("tester", "litearm123")
        assert session.username == "tester"

        test_session = client.create_test_session(
            session.token, str(uuid.uuid4()), "bench-01", "bench.run")
        assert test_session.test_session_token

        cfg = load_config()
        cfg.logs_dir = tmp_path / "logs"
        cfg.host_id = "bench-01"
        client_log_id = str(uuid.uuid4())
        record = store.build_record(
            run_id="20261128-100000-ab12",
            session=session, cfg=cfg,
            outcome={
                "ok": True, "aborted": False,
                "started_at": "2026-11-28T10:00:00+08:00",
                "ended_at": "2026-11-28T10:00:01+08:00",
                "duration_s": 1.0,
                "items": [{"id": "demo.hello", "status": "pass",
                           "script": "/x/010_hello.py"}],
            },
            client_log_id=client_log_id)
        events = tmp_path / "events.jsonl"
        events.write_text('{"t":"log","text":"hi"}\n', encoding="utf-8")
        gz, sha, gz_bytes, raw_bytes = store.gzip_file(events)
        metadata = build_metadata(
            cfg=cfg, session=session, test_session=test_session,
            client_log_id=client_log_id, record=record,
            test_item="bench.run", gz_sha256=sha,
            gz_bytes=gz_bytes, raw_bytes=raw_bytes)

        assert store.is_client_log_id(metadata["clientLogId"])
        receipt = client.upload_test_run(
            test_session.test_session_token, client_log_id,
            metadata, gz)
        assert receipt.ok
        assert receipt.log_id
    finally:
        server.stop()


def test_mock_rejects_non_uuid_client_log_id(tmp_path):
    """mock 必须与服务端同一条判据，否则本地永远测不出契约漂移。"""
    server = MockAuthServer(REPO / "server" / "users.json", tmp_path / "uploads",
                            "127.0.0.1", 0)
    server.start()
    try:
        client = ServerClient(server.url, timeout=5)
        session = client.login("tester", "litearm123")
        test_session = client.create_test_session(
            session.token, str(uuid.uuid4()), "bench-01", "bench.run")
        events = tmp_path / "events.jsonl"
        events.write_text('{"t":"log","text":"hi"}\n', encoding="utf-8")
        gz, sha, gz_bytes, raw_bytes = store.gzip_file(events)
        cfg = load_config()
        metadata = build_metadata(
            cfg=cfg, session=session, test_session=test_session,
            client_log_id="20261203-093709-2ead", record={},
            test_item="bench.run", gz_sha256=sha,
            gz_bytes=gz_bytes, raw_bytes=raw_bytes)

        with pytest.raises(ApiError) as exc:
            client.upload_test_run(
                test_session.test_session_token, "20261203-093709-2ead",
                metadata, gz)
        assert exc.value.code == 400
        assert "UUID" in str(exc.value)
    finally:
        server.stop()
