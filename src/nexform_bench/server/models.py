# -*- coding: utf-8 -*-
"""产线服务器 /api/v1 的数据模型。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class TestSession:
    """一次测试会话：由 create_test_session 返回，令牌只进内存与 outbox。"""

    client_session_id: str
    test_session_id: str
    test_session_token: str
    expires_at: str = ""

    def public(self) -> dict:
        """可落本地记录的部分（不含令牌）。"""
        return {
            "client_session_id": self.client_session_id,
            "test_session_id": self.test_session_id,
            "expires_at": self.expires_at,
        }


@dataclass
class UploadReceipt:
    ok: bool = False
    log_id: str = ""
    client_log_id: str = ""
    duplicate: bool = False
    received_at: str = ""
    raw_sha256: str = ""

    @classmethod
    def from_response(cls, data: dict) -> "UploadReceipt":
        data = data or {}
        return cls(
            ok=bool(data.get("ok")),
            log_id=str(data.get("logId") or ""),
            client_log_id=str(data.get("clientLogId") or ""),
            duplicate=bool(data.get("duplicate")),
            received_at=str(data.get("receivedAt") or ""),
            raw_sha256=str(data.get("rawSha256") or ""),
        )
