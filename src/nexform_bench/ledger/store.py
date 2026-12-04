# -*- coding: utf-8 -*-
"""本地台账与运行日志。

布局（每次运行一个目录，按日期分组）::

    logs/
      2026-11-28/
        20261128-120000-ab12/
          run.json          本次运行的正式记录（原子写）
          events.jsonl      全部结构化事件（含脚本路径与时间戳）
          console.log       测试项 stdout/stderr 原始输出
          items/
            00_arm.home.log
            01_arm.estop.log
      index.jsonl         追加式总索引（日期 / 运行 / 操作员 / 脚本 / 结论）
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import secrets
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Iterable, List, Optional

SCHEMA = "nexform.bench.run.v1"


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def date_of(ts: str) -> str:
    try:
        return datetime.fromisoformat(str(ts)).date().isoformat()
    except (TypeError, ValueError):
        return datetime.now().date().isoformat()


def new_run_id(now: Optional[datetime] = None) -> str:
    moment = now or datetime.now()
    return f"{moment.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"


#: 服务端契约要求 `clientLogId` 是 UUID（`z.string().uuid()`）。这个 ID 同时
#: 用作 outbox 文件名与 `Idempotency-Key`，所以格式必须与服务端一致。
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def new_client_log_id() -> str:
    """上传记录 ID：与本地 `run_id` 解耦，必须是 UUID。"""
    return str(uuid.uuid4())


def is_client_log_id(value: object) -> bool:
    """是否已是服务端接受的 UUID 形式（小写、带连字符）。"""
    return bool(_UUID_RE.fullmatch(str(value or "").strip().lower()))


def atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def run_dir(cfg, run_id: str, started_at: str = "") -> Path:
    return Path(cfg.logs_dir) / date_of(started_at or now_iso()) / str(run_id)


def append_index(cfg, record: dict) -> Path:
    path = Path(cfg.logs_dir) / "index.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    return path


def gzip_file(path) -> tuple[bytes, str, int, int]:
    """返回 (gz 字节, sha256, 压缩后字节数, 解压后字节数)。"""
    raw = Path(path).read_bytes()
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as fh:
        fh.write(raw)
    gz = buf.getvalue()
    return gz, hashlib.sha256(gz).hexdigest(), len(gz), len(raw)


def build_record(*, run_id: str, session, cfg, outcome: dict,
                 client_log_id: str = "", client_session_id: str = "",
                 test_session_id: str = "", started_at: str = "",
                 ended_at: str = "", device_serial: str = "",
                 console_path: str = "") -> dict:
    items = list(outcome.get("items") or [])
    started = started_at or str(outcome.get("started_at") or now_iso())
    ended = ended_at or str(outcome.get("ended_at") or now_iso())
    overall_ok = bool(outcome.get("ok"))
    aborted = bool(outcome.get("aborted"))
    return {
        "schema": SCHEMA,
        "run_id": str(run_id),
        "client_log_id": str(client_log_id),
        "client_session_id": str(client_session_id),
        "test_session_id": str(test_session_id),
        "tester": str(getattr(session, "username", "") or ""),
        "tester_name": str(getattr(session, "display_name", "") or ""),
        "host_id": str(getattr(cfg, "host_id", "") or ""),
        "product_model": str(getattr(cfg, "product_model", "") or ""),
        "device_serial": str(device_serial
                             or getattr(cfg, "device_serial", "")
                             or "unknown"),
        "software_version": cfg.software_version(),
        "profile": str(getattr(cfg, "profile", "") or ""),
        "fake": bool(getattr(cfg, "fake", False)),
        "date": date_of(started),
        "started_at": started,
        "ended_at": ended,
        "duration_s": round(float(outcome.get("duration_s") or 0.0), 2),
        "result": "aborted" if aborted else ("pass" if overall_ok else "fail"),
        "overall_ok": overall_ok,
        "aborted": aborted,
        "abort_reason": str(outcome.get("abort_reason") or ""),
        "item_ids": [str(i.get("id") or "") for i in items],
        "scripts": [str(i.get("script") or "") for i in items],
        "items": items,
        "console_log": str(console_path or ""),
    }


def index_entry(record: dict) -> dict:
    """总索引行：足够定位「哪天、哪次、谁、跑了哪些脚本、结论」。"""
    return {
        "ts": record.get("ended_at") or record.get("started_at"),
        "date": record.get("date"),
        "run_id": record.get("run_id"),
        "tester": record.get("tester"),
        "host_id": record.get("host_id"),
        "product_model": record.get("product_model"),
        "device_serial": record.get("device_serial"),
        "result": record.get("result"),
        "overall_ok": record.get("overall_ok"),
        "aborted": record.get("aborted"),
        "item_ids": list(record.get("item_ids") or []),
        "scripts": list(record.get("scripts") or []),
        "run_dir": record.get("run_dir"),
        "client_log_id": record.get("client_log_id"),
    }


def read_index(cfg, limit: int = 0) -> List[dict]:
    path = Path(cfg.logs_dir) / "index.jsonl"
    if not path.is_file():
        return []
    rows: List[dict] = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    if limit > 0:
        rows = rows[-limit:]
    return rows


def find_runs(cfg, date: str = "", item: str = "", script: str = "") -> Iterable[dict]:
    for row in read_index(cfg):
        if date and row.get("date") != date:
            continue
        if item and item not in (row.get("item_ids") or []):
            continue
        if script and not any(str(script) in str(p) for p in (row.get("scripts") or [])):
            continue
        yield row
