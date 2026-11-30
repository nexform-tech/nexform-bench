# -*- coding: utf-8 -*-
"""产线服务器 `/api/v1` 客户端（标准库 urllib，无第三方依赖）。

协议见产线服务器 `docs/host-integration.zh-CN.md`。令牌只进内存与 outbox，
绝不写进本地结果/诊断/界面日志。
"""
from __future__ import annotations

import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

from ..auth.session import UserSession
from .models import TestSession, UploadReceipt


class ApiError(Exception):
    """协议的失败。kind: auth / retryable / permanent；code 为 HTTP 状态码。"""

    def __init__(self, message: str, code: int = 0, kind: str = "retryable",
                 retry_after: float = 0.0, error_code: str = ""):
        super().__init__(message)
        self.code = int(code)
        self.kind = str(kind)
        self.retry_after = float(retry_after or 0.0)
        self.error_code = str(error_code or "")


def _kind_for(code: int) -> str:
    if code == 0:
        return "retryable"
    if code in (408, 425, 429) or code >= 500:
        return "retryable"
    if code == 401:
        return "auth"
    return "permanent"


def _read_error(exc: urllib.error.HTTPError) -> tuple[str, str]:
    """返回 (给人看的话, 服务端错误码)。"""
    try:
        raw = exc.read().decode("utf-8", "replace")
        data = json.loads(raw)
    except Exception:                            # noqa: BLE001
        return (exc.reason if isinstance(exc.reason, str) else "请求失败"), ""
    if not isinstance(data, dict):
        return str(data), ""
    err = data.get("error")
    if isinstance(err, dict):
        code = str(err.get("code") or err.get("error") or "")
        msg = str(err.get("message") or err.get("detail") or code or "请求失败")
        return msg, code
    if isinstance(err, str):
        return err, str(err)
    return str(data.get("message") or data.get("detail") or "请求失败"), ""


def _retry_after(headers) -> float:
    try:
        return max(0.0, float(headers.get("Retry-After") or 0))
    except (TypeError, ValueError):
        return 0.0


def build_multipart(metadata: dict, gz_bytes: bytes) -> tuple[bytes, str]:
    """构造 multipart/form-data：metadata(JSON) + raw(gzip)。"""
    boundary = "----LitearmHost" + secrets.token_hex(16)
    meta = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
    head = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="metadata"\r\n'
        "Content-Type: application/json\r\n\r\n"
    ).encode("utf-8")
    mid = (
        f"\r\n--{boundary}\r\n"
        'Content-Disposition: form-data; name="raw"; filename="diag.jsonl.gz"\r\n'
        "Content-Type: application/gzip\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    body = head + meta + mid + gz_bytes + tail
    return body, f"multipart/form-data; boundary={boundary}"


class ServerClient:
    def __init__(self, base_url: str, timeout: float = 15.0):
        self.base_url = str(base_url).rstrip("/")
        self.timeout = float(timeout)

    # ── 底层 ────────────────────────────────────────────────────────────────
    def _request(self, method: str, path: str,
                 payload: Optional[dict] = None, token: str = "",
                 headers: Optional[dict] = None,
                 body: Optional[bytes] = None,
                 content_type: str = "") -> dict:
        url = self.base_url + path
        hdrs = {"Accept": "application/json",
                "User-Agent": "nexform-bench/0.1"}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            hdrs["Content-Type"] = "application/json; charset=utf-8"
        elif body is not None and content_type:
            hdrs["Content-Type"] = content_type
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        if headers:
            hdrs.update(headers)

        req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
                if not raw:
                    return {}
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            msg, error_code = _read_error(exc)
            raise ApiError(msg, exc.code, _kind_for(exc.code),
                           _retry_after(exc.headers), error_code) from exc
        except urllib.error.URLError as exc:
            raise ApiError(f"连不上服务器 {self.base_url}：{exc.reason}",
                           0, "retryable") from exc
        except (TimeoutError, OSError) as exc:
            raise ApiError(f"服务器请求失败：{exc}", 0, "retryable") from exc
        except json.JSONDecodeError as exc:
            raise ApiError(f"服务器返回的不是 JSON：{exc}", 0, "retryable") from exc

    # ── 业务 ────────────────────────────────────────────────────────────────
    def health(self) -> bool:
        try:
            return bool(self._request("GET", "/health").get("ok"))
        except ApiError:
            return False

    def product_models(self, login_token: str) -> Optional[list[str]]:
        """启用中的产品型号名称；服务端未提供目录时返回 None。

        返回 None 表示响应里没有 `models` 列表（旧版服务端或端点不可用），
        调用方应跳过预检而不是把空目录当成“型号全部缺失”。
        """
        data = self._request("GET", "/api/v1/product-models", token=login_token)
        models = data.get("models")
        if not isinstance(models, list):
            return None
        names = set()
        for item in models:
            name = item.get("name") if isinstance(item, dict) else item
            if name:
                names.add(str(name))
        return sorted(names)

    def login(self, username: str, password: str) -> UserSession:
        username = (username or "").strip()
        if not username or not password:
            raise ApiError("请输入用户名和密码", 0, "permanent")
        data = self._request("POST", "/api/v1/auth/login",
                             {"username": username, "password": password})
        if not data.get("ok") or not data.get("token"):
            raise ApiError(str(data.get("error") or "登录失败"), 0, "permanent")
        user = data.get("user") or {}
        ttl = float(data.get("expiresIn") or data.get("expires_in") or 0)
        now = time.time()
        return UserSession(
            username=str(user.get("username") or username),
            display_name=str(user.get("displayName") or user.get("display_name")
                             or user.get("username") or username),
            token=str(data["token"]),
            server_url=self.base_url,
            issued_at=now,
            expires_at=(now + ttl) if ttl > 0 else 0.0,
            user_id=str(user.get("id") or ""),
            role=str(user.get("role") or ""),
        )

    def create_test_session(self, login_token: str, client_session_id: str,
                            host_id: str, test_item: str) -> TestSession:
        data = self._request(
            "POST", "/api/v1/test-sessions",
            {"clientSessionId": client_session_id, "hostId": host_id,
             "testItem": test_item},
            token=login_token)
        if not data.get("ok") or not data.get("testSessionToken"):
            raise ApiError(str(data.get("error") or "创建测试会话失败"),
                           0, "permanent")
        return TestSession(
            client_session_id=client_session_id,
            test_session_id=str(data.get("testSessionId") or ""),
            test_session_token=str(data["testSessionToken"]),
            expires_at=str(data.get("expiresAt") or ""),
        )

    def upload_test_run(self, test_session_token: str, client_log_id: str,
                        metadata: dict, gz_bytes: bytes) -> UploadReceipt:
        body, ctype = build_multipart(metadata, gz_bytes)
        data = self._request(
            "POST", "/api/v1/test-runs", body=body, content_type=ctype,
            token=test_session_token,
            headers={"Idempotency-Key": str(client_log_id)})
        return UploadReceipt.from_response(data)

    def get_test_run(self, test_session_token: str, client_log_id: str) -> dict:
        """200 返回记录；404 抛 ApiError(code=404, kind=permanent)。"""
        return self._request(
            "GET", f"/api/v1/test-runs/{urllib.parse.quote(str(client_log_id))}",
            token=test_session_token)
