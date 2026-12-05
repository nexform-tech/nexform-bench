# -*- coding: utf-8 -*-
"""极简上传队列：一个待传目录，一个失败目录。

每个上传是一对文件::

    pending/<clientLogId>.json      metadata（发送时再补 testSessionId）
    pending/<clientLogId>.jsonl.gz  压缩后的 events.jsonl

上传成功删掉两个文件；服务端明确拒绝（4xx）移到 ``failed/``；断网或 5xx
留在 ``pending/``，下一轮再传。没有 attempts、退避或令牌落盘。
"""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Tuple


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
        self.pending_dir = self.root / "pending"
        self.failed_dir = self.root / "failed"
        for directory in (self.root, self.pending_dir, self.failed_dir):
            directory.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(directory, 0o700)
            except OSError:
                pass
        self._migrate_legacy()

    # ── 路径 ────────────────────────────────────────────────────────────────
    def entry_path(self, client_log_id: str, failed: bool = False) -> Path:
        base = self.failed_dir if failed else self.pending_dir
        return base / f"{client_log_id}.json"

    def payload_path(self, client_log_id: str, failed: bool = False) -> Path:
        base = self.failed_dir if failed else self.pending_dir
        return base / f"{client_log_id}.jsonl.gz"

    # ── 写 ──────────────────────────────────────────────────────────────────
    def enqueue(self, *, client_log_id: str, metadata: dict,
                gz_bytes: bytes) -> dict:
        cid = str(client_log_id)
        _atomic_write(self.payload_path(cid), bytes(gz_bytes))
        entry = {
            "clientLogId": cid,
            # 会话 ID 固定下来：断线重传时服务端按 (hostId, clientSessionId)
            # 返回**同一个**会话，幂等返回已有日志才不会 409。
            "clientSessionId": str(uuid.uuid4()),
            "createdAt": now_iso(),
            "lastError": "",
            "metadata": dict(metadata),
        }
        _atomic_write(self.entry_path(cid),
                      json.dumps(entry, ensure_ascii=False).encode("utf-8"))
        return entry

    def set_error(self, client_log_id: str, error: str) -> None:
        self._update(client_log_id, lastError=str(error))

    def set_session(self, client_log_id: str, client_session_id: str) -> None:
        self._update(client_log_id, clientSessionId=str(client_session_id))

    def _update(self, client_log_id: str, **fields) -> None:
        entry = self._read_one(self.entry_path(client_log_id))
        if entry is None:
            return
        entry.update(fields)
        try:
            _atomic_write(self.entry_path(client_log_id),
                          json.dumps(entry, ensure_ascii=False).encode("utf-8"))
        except OSError:
            pass

    def fail(self, client_log_id: str, error: str) -> None:
        cid = str(client_log_id)
        entry = self._read_one(self.entry_path(cid)) or {
            "clientLogId": cid, "metadata": {}}
        entry["lastError"] = str(error)
        try:
            _atomic_write(self.entry_path(cid, failed=True),
                          json.dumps(entry, ensure_ascii=False).encode("utf-8"))
            payload = self.payload_path(cid)
            if payload.is_file():
                os.replace(payload, self.payload_path(cid, failed=True))
            self.entry_path(cid).unlink(missing_ok=True)
        except OSError:
            pass

    def remove(self, client_log_id: str) -> None:
        cid = str(client_log_id)
        for path in (self.entry_path(cid), self.payload_path(cid)):
            try:
                path.unlink()
            except OSError:
                pass

    # ── 读 ──────────────────────────────────────────────────────────────────
    def pending(self) -> List[dict]:
        return self._read_dir(self.pending_dir)

    def failed(self) -> List[dict]:
        return self._read_dir(self.failed_dir)

    def counts(self) -> Tuple[int, int]:
        return len(self.pending()), len(self.failed())

    def requeue_failed(self) -> int:
        count = 0
        for entry in self.failed():
            cid = str(entry["clientLogId"])
            entry["lastError"] = ""
            try:
                _atomic_write(self.entry_path(cid),
                              json.dumps(entry, ensure_ascii=False).encode("utf-8"))
                payload = self.payload_path(cid, failed=True)
                if payload.is_file():
                    os.replace(payload, self.payload_path(cid))
                self.entry_path(cid, failed=True).unlink(missing_ok=True)
            except OSError:
                continue
            count += 1
        return count

    @staticmethod
    def _read_one(path: Path):
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return None
        return entry if isinstance(entry, dict) else None

    @classmethod
    def _read_dir(cls, directory: Path) -> List[dict]:
        out = []
        for path in sorted(directory.glob("*.json")):
            entry = cls._read_one(path)
            if entry is not None and entry.get("clientLogId"):
                out.append(entry)
        return out

    # ── 旧版迁移 ────────────────────────────────────────────────────────────
    def _migrate_legacy(self) -> None:
        """旧版把条目直接放在根目录；按状态移进 pending/ 或 failed/。

        旧条目里的会话令牌不再使用——上传前会重新建会话。
        """
        for path in sorted(self.root.glob("*.json")):
            entry = self._read_one(path)
            if entry is None or not entry.get("clientLogId"):
                continue
            cid = str(entry["clientLogId"])
            target = (self.failed_dir if entry.get("status") == "permanent"
                      else self.pending_dir)
            for key in ("status", "attempts", "nextAt", "serverUrl",
                        "testSessionToken", "tester"):
                entry.pop(key, None)
            try:
                _atomic_write(target / f"{cid}.json",
                              json.dumps(entry, ensure_ascii=False).encode("utf-8"))
                payload = self.root / f"{cid}.jsonl.gz"
                if payload.is_file():
                    os.replace(payload, target / payload.name)
                path.unlink()
            except OSError:
                continue
