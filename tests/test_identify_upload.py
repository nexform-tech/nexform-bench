from __future__ import annotations

import gzip
from pathlib import Path

from nexform_bench.config import load_config
from nexform_bench.ledger import store
from nexform_bench.mock_auth_server import MockAuthServer
from nexform_bench.server.client import ServerClient
from nexform_bench.server.outbox import Outbox
from nexform_bench.server.payloads import IDENTIFY_SCHEMA, enqueue_identify_files
from nexform_bench.server.uploader import OutboxUploader

REPO = Path(__file__).resolve().parents[1]


def _record():
    return {
        "run_id": "20261205-100000-ab12",
        "test_item": "arm.full.bare",
        "product_model": "LiteArm",
        "device_serial": "SN-001",
        "software_version": "0.5.0",
        "host_id": "bench-01",
        "started_at": "2026-12-05T10:00:00+08:00",
        "ended_at": "2026-12-05T10:10:00+08:00",
        "result": "pass",
    }


def _run_dir(tmp_path):
    folder = tmp_path / "run" / "identify"
    folder.mkdir(parents=True)
    path = folder / "SN_test.yaml"
    path.write_text("robot_group:\n  robot: []\n", encoding="utf-8")
    return tmp_path / "run", path


def test_identify_file_is_a_separate_queued_record(tmp_path):
    cfg = load_config()
    cfg.host_id = "bench-01"
    session = type("S", (), {"username": "tester", "display_name": "测试员"})()
    run_dir, path = _run_dir(tmp_path)
    outbox = Outbox(tmp_path / "outbox")
    record = _record()
    record["result"] = "fail"

    files = enqueue_identify_files(outbox, cfg=cfg, session=session,
                                   record=record, run_dir=run_dir)

    assert len(files) == 1
    cid = files[0]["client_log_id"]
    assert store.is_client_log_id(cid)
    entry = outbox.pending()[0]
    assert entry["metadata"]["schema"] == IDENTIFY_SCHEMA
    assert entry["metadata"]["result"] == "PASS"
    assert entry["metadata"]["resultPayload"]["run_result"] == "fail"
    assert entry["metadata"]["testItem"] == "arm.full.bare"
    assert entry["metadata"]["deviceSerial"] == "SN-001"
    assert entry["metadata"]["resultPayload"]["file"] == "SN_test.yaml"
    assert entry["metadata"]["resultPayload"]["client_log_id"] == cid
    gz = outbox.payload_path(cid).read_bytes()
    assert gzip.decompress(gz) == path.read_bytes()


def test_identify_file_uploads_successfully(tmp_path):
    server = MockAuthServer(REPO / "server" / "users.json",
                            tmp_path / "uploads", "127.0.0.1", 0)
    server.start()
    try:
        client = ServerClient(server.url, timeout=3)
        session = client.login("tester", "litearm123")
        cfg = load_config()
        cfg.host_id = "bench-01"
        run_dir, _path = _run_dir(tmp_path)
        outbox = Outbox(tmp_path / "outbox")
        enqueue_identify_files(outbox, cfg=cfg, session=session,
                               record=_record(), run_dir=run_dir)

        uploader = OutboxUploader(client, outbox, cfg, session.token)
        uploader._send(outbox.pending()[0])

        assert outbox.counts() == (0, 0)
        assert any(p.is_file() for p in (tmp_path / "uploads").rglob("*"))
    finally:
        server.stop()
