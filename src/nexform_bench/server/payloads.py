# -*- coding: utf-8 -*-
"""本地运行记录 → `/api/v1` 的 metadata 与 resultPayload。"""
from __future__ import annotations

from pathlib import Path

from ..ledger import store
from .outbox import now_iso

SCHEMA = "nexform.bench.run.v1"
IDENTIFY_SCHEMA = "nexform.bench.identify.v1"


def result_wire(record: dict) -> str:
    """服务端只接受大写 PASS / FAIL / ABORTED。"""
    value = str(record.get("result") or "fail").strip().lower()
    return {"pass": "PASS", "fail": "FAIL", "aborted": "ABORTED"}.get(value, "FAIL")


def build_metadata(*, cfg, session, client_log_id: str,
                   record: dict, test_item: str, gz_sha256: str,
                   gz_bytes: int, raw_bytes: int, schema: str = SCHEMA,
                   result_payload: dict | None = None) -> dict:
    """上传 metadata。`testSessionId` 由上传线程在发送前补上。"""
    return {
        "clientLogId": str(client_log_id),
        "hostId": str(getattr(cfg, "host_id", "") or ""),
        "testItem": str(test_item),
        "productModel": str(record.get("product_model")
                            or getattr(cfg, "product_model", "") or ""),
        "deviceSerial": str(record.get("device_serial") or "unknown"),
        "softwareVersion": str(record.get("software_version") or ""),
        "firmwareVersion": str(getattr(cfg, "firmware_version", "unknown") or "unknown"),
        "schema": str(schema),
        "tester": str(getattr(session, "username", "") or ""),
        "testerName": str(getattr(session, "display_name", "") or ""),
        "startedAt": str(record.get("started_at") or ""),
        "endedAt": str(record.get("ended_at") or now_iso()),
        "result": result_wire(record),
        "resultPayload": record if result_payload is None else result_payload,
        "rawSha256": str(gz_sha256),
        "rawBytes": int(gz_bytes),
        "rawUncompressedBytes": int(raw_bytes),
    }


def enqueue_identify_files(outbox, *, cfg, session, record: dict,
                           run_dir) -> list[dict]:
    """把运行目录 `identify/SN_*.yaml` 各作为一个独立上传记录入队。

    原始载荷是该 YAML 的 gzip；metadata 用 `nexform.bench.identify.v1` 区分。
    """
    folder = Path(run_dir) / "identify"
    if not folder.is_dir():
        return []
    out = []
    for path in sorted(folder.glob("SN_*.yaml")):
        gz, sha, gz_bytes, raw_bytes = store.gzip_file(path)
        client_log_id = store.new_client_log_id()
        payload = {
            "kind": "identify_params",
            "file": path.name,
            "sha256": sha,
            "bytes": path.stat().st_size,
            "run_id": record.get("run_id"),
            "run_result": record.get("result"),
            "client_log_id": client_log_id,
            "host_id": record.get("host_id"),
            "device_serial": record.get("device_serial"),
            "test_item": record.get("test_item"),
            "started_at": record.get("started_at"),
            "ended_at": record.get("ended_at"),
        }
        # 文件本身有效即 PASS；整轮结果放在 resultPayload.run_result。
        artifact = dict(record, result="pass")
        metadata = build_metadata(
            cfg=cfg, session=session, client_log_id=client_log_id,
            record=artifact, test_item=record.get("test_item") or "",
            gz_sha256=sha, gz_bytes=gz_bytes, raw_bytes=raw_bytes,
            schema=IDENTIFY_SCHEMA, result_payload=payload)
        outbox.enqueue(client_log_id=client_log_id,
                       metadata=metadata, gz_bytes=gz)
        out.append({"client_log_id": client_log_id,
                    "file": path.name, "sha256": sha})
    return out
