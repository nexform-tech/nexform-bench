# -*- coding: utf-8 -*-
"""本地运行记录 → `/api/v1` 的 metadata 与 resultPayload。"""
from __future__ import annotations

from .outbox import now_iso

SCHEMA = "nexform.bench.run.v1"


def result_wire(record: dict) -> str:
    """服务端只接受大写 PASS / FAIL / ABORTED。"""
    value = str(record.get("result") or "fail").strip().lower()
    return {"pass": "PASS", "fail": "FAIL", "aborted": "ABORTED"}.get(value, "FAIL")


def build_metadata(*, cfg, session, test_session, client_log_id: str,
                   record: dict, test_item: str, gz_sha256: str,
                   gz_bytes: int, raw_bytes: int) -> dict:
    return {
        "clientLogId": str(client_log_id),
        "clientSessionId": str(getattr(test_session, "client_session_id", "") or ""),
        "testSessionId": str(getattr(test_session, "test_session_id", "") or ""),
        "hostId": str(getattr(cfg, "host_id", "") or ""),
        "testItem": str(test_item),
        "productModel": str(record.get("product_model")
                            or getattr(cfg, "product_model", "") or ""),
        "deviceSerial": str(record.get("device_serial") or "unknown"),
        "softwareVersion": str(record.get("software_version") or ""),
        "firmwareVersion": str(getattr(cfg, "firmware_version", "unknown") or "unknown"),
        "schema": SCHEMA,
        "tester": str(getattr(session, "username", "") or ""),
        "testerName": str(getattr(session, "display_name", "") or ""),
        "startedAt": str(record.get("started_at") or ""),
        "endedAt": str(record.get("ended_at") or now_iso()),
        "result": result_wire(record),
        "resultPayload": record,
        "rawSha256": str(gz_sha256),
        "rawBytes": int(gz_bytes),
        "rawUncompressedBytes": int(raw_bytes),
    }
