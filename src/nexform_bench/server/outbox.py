# -*- coding: utf-8 -*-
"""持久上传队列：本地记录先落盘，上传成功才删。

目录 0700、条目 0600（测试会话令牌是凭据）。中断/断电后重启继续传。
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

STATUS_PENDING = "pending"
STATUS_PERMANENT = "permanent"


def now_iso() -> str:
    return (datetime.now(timezone.utc).isoformat(timespec="seconds")
            .replace("+00:00", "Z"))


def _atomic_write(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        os.chmod(path, mode)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Outbox:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass

    # ── 迁移 ────────────────────────────────────────────────────────────────
    def migrate_client_ids(self) -> int:
        """把历史条目里非 UUID 的 clientLogId 换成新 UUID。

        `clientLogId` 同时是 outbox 文件名与 `Idempotency-Key`；服务端要求
        UUID。旧版本用本地 run_id（时间戳格式）占了这个位置，这些记录从未
        上传成功，换 ID 不会破坏幂等。返回迁移条数。
        """
        from ..ledger.store import is_client_log_id, new_client_log_id

        migrated = 0
        for path in sorted(self.root.glob("*.json")):
            try:
                entry = json.loads(path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                continue
            if not isinstance(entry, dict):
                continue
            old = str(entry.get("clientLogId") or "")
            if not old or is_client_log_id(old):
                continue
            new = new_client_log_id()
            old_payload = self.payload_path(old)
            if old_payload.is_file():
                try:
                    os.replace(old_payload, self.payload_path(new))
                except OSError:
                    continue             # 载荷还在，不动条目
            entry["clientLogId"] = new
            metadata = entry.get("metadata")
            if isinstance(metadata, dict):
                metadata["clientLogId"] = new
                record = metadata.get("resultPayload")
                if isinstance(record, dict):
                    record["client_log_id"] = new
            try:
                _atomic_write(self.entry_path(new),
                              json.dumps(entry, ensure_ascii=False).encode("utf-8"))
            except OSError:
                continue
            try:
                path.unlink()
            except OSError:
                pass
            migrated += 1
        return migrated

    # ── 路径 ────────────────────────────────────────────────────────────────
    def entry_path(self, client_log_id: str) -> Path:
        return self.root / f"{client_log_id}.json"

    def payload_path(self, client_log_id: str) -> Path:
        return self.root / f"{client_log_id}.jsonl.gz"

    # ── 写 ──────────────────────────────────────────────────────────────────
    def enqueue(self, *, client_log_id: str, test_session_token: str,
                metadata: dict, gz_bytes: bytes, tester: str = "",
                server_url: str = "") -> dict:
        cid = str(client_log_id)
        self.payload_path(cid).write_bytes(bytes(gz_bytes))
        try:
            os.chmod(self.payload_path(cid), 0o600)
        except OSError:
            pass
        entry = {
            "clientLogId": cid,
            "testSessionToken": str(test_session_token or ""),
            "serverUrl": str(server_url or ""),
            "tester": str(tester or ""),
            "metadata": dict(metadata),
            "createdAt": now_iso(),
            "status": STATUS_PENDING,
            "attempts": 0,
            "nextAt": 0.0,
            "lastError": "",
        }
        self.mark(cid, **entry)
        return entry

    def mark(self, client_log_id: str, **fields) -> Optional[dict]:
        cid = str(client_log_id)
        path = self.entry_path(cid)
        entry: dict = {}
        if path.is_file():
            try:
                entry = json.loads(path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                entry = {}
        entry.update(fields)
        entry["clientLogId"] = cid
        try:
            _atomic_write(path, json.dumps(entry, ensure_ascii=False).encode("utf-8"))
        except OSError:
            return None
        return entry

    def remove(self, client_log_id: str) -> None:
        cid = str(client_log_id)
        for path in (self.entry_path(cid), self.payload_path(cid)):
            try:
                path.unlink()
            except OSError:
                pass

    # ── 读 ──────────────────────────────────────────────────────────────────
    def _entries(self) -> list:
        out = []
        for path in sorted(self.root.glob("*.json")):
            try:
                entry = json.loads(path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                continue
            if isinstance(entry, dict) and entry.get("clientLogId"):
                out.append(entry)
        return out

    def next_due(self, now: Optional[float] = None) -> Optional[dict]:
        import time

        moment = time.time() if now is None else float(now)
        for entry in self._entries():
            if entry.get("status") != STATUS_PENDING:
                continue
            try:
                due = float(entry.get("nextAt") or 0.0)
            except (TypeError, ValueError):
                due = 0.0
            if due <= moment:
                return entry
        return None

    def counts(self, tester: str = "") -> tuple[int, int]:
        pending = permanent = 0
        for entry in self._entries():
            if tester and str(entry.get("tester") or "") != str(tester):
                continue
            if entry.get("status") == STATUS_PENDING:
                pending += 1
            elif entry.get("status") == STATUS_PERMANENT:
                permanent += 1
        return pending, permanent

    def requeue_permanent(self, tester: str = "") -> int:
        count = 0
        for entry in self._entries():
            if tester and str(entry.get("tester") or "") != str(tester):
                continue
            if entry.get("status") != STATUS_PERMANENT:
                continue
            self.mark(entry["clientLogId"], status=STATUS_PENDING,
                      attempts=0, nextAt=0.0, lastError="")
            count += 1
        return count
