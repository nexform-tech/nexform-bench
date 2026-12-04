from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

from nexform_bench.config import load_config
from nexform_bench.ledger import store


def test_client_log_id_is_uuid_and_run_id_is_not():
    cid = store.new_client_log_id()
    assert store.is_client_log_id(cid)
    assert cid == str(uuid.UUID(cid))
    assert not store.is_client_log_id(store.new_run_id())
    assert not store.is_client_log_id("c3")
    assert not store.is_client_log_id("")


def test_record_and_index(tmp_path):
    cfg = load_config()
    cfg.logs_dir = tmp_path / "logs"
    session = SimpleNamespace(username="tester", display_name="产线演示账号")
    outcome = {
        "ok": True, "aborted": False,
        "started_at": "2026-11-28T10:00:00+08:00",
        "ended_at": "2026-11-28T10:00:05+08:00",
        "duration_s": 5.0,
        "items": [{
            "id": "demo.hello", "title": "自检",
            "script": "/repo/items/demo/010_hello.py",
            "status": "pass", "detail": "", "duration_s": 0.4, "data": {},
            "index": 0,
        }],
    }
    record = store.build_record(
        run_id="20261128-100000-ab12", session=session, cfg=cfg,
        outcome=outcome, client_log_id="20261128-100000-ab12",
        device_serial="SN-001", console_path="/tmp/console.log")
    assert record["device_serial"] == "SN-001"
    assert record["result"] == "pass"
    assert record["date"] == "2026-11-28"
    assert record["scripts"] == ["/repo/items/demo/010_hello.py"]

    run_dir = store.run_dir(cfg, record["run_id"], record["started_at"])
    run_dir.mkdir(parents=True)
    record["run_dir"] = str(run_dir)
    store.atomic_json(run_dir / "run.json", record)
    assert json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["run_id"] \
        == "20261128-100000-ab12"

    store.append_index(cfg, store.index_entry(record))
    rows = store.read_index(cfg)
    assert len(rows) == 1
    assert rows[0]["date"] == "2026-11-28"
    assert rows[0]["item_ids"] == ["demo.hello"]
    assert rows[0]["scripts"] == ["/repo/items/demo/010_hello.py"]


def test_gzip_roundtrip(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text('{"t":"log"}\n', encoding="utf-8")
    gz, sha, gz_bytes, raw_bytes = store.gzip_file(path)
    assert gz_bytes > 0
    assert raw_bytes == len(path.read_bytes())
    assert len(sha) == 64


def test_find_runs_by_date_and_script(tmp_path):
    cfg = load_config()
    cfg.logs_dir = tmp_path / "logs"
    store.append_index(cfg, {
        "date": "2026-11-28", "run_id": "a", "item_ids": ["demo.hello"],
        "scripts": ["/x/010_hello.py"]})
    store.append_index(cfg, {
        "date": "2026-11-29", "run_id": "b", "item_ids": ["demo.state"],
        "scripts": ["/x/020_state.py"]})
    assert [r["run_id"] for r in store.find_runs(cfg, date="2026-11-28")] == ["a"]
    assert [r["run_id"] for r in store.find_runs(cfg, item="demo.state")] == ["b"]
    assert [r["run_id"] for r in store.find_runs(cfg, script="010_hello")] == ["a"]


def test_corrupt_index_line_is_skipped(tmp_path):
    cfg = load_config()
    cfg.logs_dir = tmp_path / "logs"
    (tmp_path / "logs").mkdir(parents=True)
    (tmp_path / "logs" / "index.jsonl").write_text(
        "这不是 JSON\n"
        '{"run_id":"a","date":"2026-11-29","item_ids":[],"scripts":[]}\n',
        encoding="utf-8")
    rows = store.read_index(cfg)
    assert [r["run_id"] for r in rows] == ["a"]
