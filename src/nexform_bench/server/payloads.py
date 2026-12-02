# -*- coding: utf-8 -*-
"""本地运行记录 → `/api/v1` 的 metadata 与 resultPayload。"""
from __future__ import annotations

from .outbox import now_iso

SCHEMA = "nexform.bench.run.v1"


def default_test_item(cfg, record: dict) -> str:
    """整次运行映射到哪个服务端 testItem。

    单项可以声明自己的 `test_item`；一次运行只上传一条记录，所以取第一个
    显式声明的值，否则用配置默认值。服务端若要求每项一条，需要先注册型号。
    """
    for item in record.get("items") or []:
        value = str(item.get("test_item") or "").strip()
        if value:
            return value
    return str(getattr(cfg, "server_default_test_item", "") or "bench.run")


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
