# -*- coding: utf-8 -*-
"""占位产线服务器：实现上位机接入协议 `/api/v1`（仅标准库）。

⚠️ 仅供本机/离线联调：
  · 默认只绑定 127.0.0.1；
  · 登录令牌与会话只存在内存，进程退出即失效；
  · 测试日志落本地 `server/uploads/`，不提供审计/备份保证。

端点：
  GET  /health
  POST /api/v1/auth/login        → {ok, token, expiresIn, user{...}}
  GET  /api/v1/product-models    → {ok, models[{id,name}]}（配置了型号时）
  POST /api/v1/test-sessions     → {ok, testSessionId, testSessionToken, expiresAt}
  POST /api/v1/test-runs         → multipart/form-data（metadata + gzip raw）
  GET  /api/v1/test-runs/<id>    → 200 / 404

`GET /api/v1/product-models` 默认不提供（404），与旧版服务端一致；需要验证
型号预检时，用 `MockAuthServer(..., product_models=[...])` 或
`mock_auth_server.py --product-models LiteArm,LiteGrip` 打开。
"""
from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timezone
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, Optional, Tuple

MAX_BODY = 64 * 1024 * 1024          # 50 MiB 压缩日志 + 元数据余量
MAX_METADATA = 2 * 1024 * 1024
MAX_RAW = 50 * 1024 * 1024
TOKEN_TTL = 12 * 3600
SESSION_TTL = 30 * 24 * 3600
FAIL_LIMIT = 5
FAIL_LOCK_S = 60

REQUIRED_METADATA = (
    "clientLogId", "testSessionId", "schema", "testItem", "deviceSerial",
    "productModel", "softwareVersion", "firmwareVersion", "startedAt",
    "endedAt", "result", "resultPayload", "rawSha256", "rawBytes",
    "rawUncompressedBytes",
)

#: 与服务端 `testRunMetadataSchema` 同一条判据：`clientLogId` 必须是 UUID。
#: 不校验的话，客户端用本地 run_id 冒充 clientLogId 的缺陷在本机（--mock /
#: --fake）永远测不出来。
UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def _iso(ts: Optional[float] = None) -> str:
    when = datetime.fromtimestamp(ts, timezone.utc) if ts else datetime.now(timezone.utc)
    return when.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def hash_password(password: str, salt: bytes, iterations: int) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt,
                               int(iterations)).hex()


# ═════════════════════════════════════════════════════════════════════════════
#  用户 / 登录令牌 / 测试会话 / 测试日志
# ═════════════════════════════════════════════════════════════════════════════
class UsersStore:
    """users.json 读取与口令校验（pbkdf2_sha256 + compare_digest）。"""

    def __init__(self, path):
        self.path = Path(path)

    def _load(self) -> Dict[str, dict]:
        with open(self.path, "r", encoding="utf-8") as f:
            data = json.load(f)
        users = data.get("users")
        if not isinstance(users, list):
            raise ValueError("users.json 缺少 users 列表")
        return {str(u.get("username")): u for u in users}

    def verify(self, username: str, password: str) -> Optional[dict]:
        try:
            users = self._load()
        except (OSError, ValueError, json.JSONDecodeError):
            return None
        u = users.get(str(username))
        if not u:
            return None
        try:
            salt = bytes.fromhex(str(u["salt"]))
            want = str(u["hash"])
            iterations = int(u.get("iterations", 200000))
        except (KeyError, ValueError):
            return None
        got = hash_password(password, salt, iterations)
        if hmac.compare_digest(got, want):
            return {
                "id": str(u.get("id") or f"usr_{uuid.uuid4().hex[:12]}"),
                "username": str(u["username"]),
                "display_name": str(u.get("display_name") or u["username"]),
                "role": str(u.get("role") or "TESTER"),
            }
        return None


class TokenStore:
    """登录令牌（内存，TTL）。"""

    def __init__(self, ttl: int = TOKEN_TTL):
        self.ttl = int(ttl)
        self._tokens: Dict[str, dict] = {}
        self._lock = threading.Lock()

    def issue(self, user: dict) -> Tuple[str, int]:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._tokens[token] = {**user, "expires_at": time.time() + self.ttl}
        return token, self.ttl

    def verify(self, token: str) -> Optional[dict]:
        if not token:
            return None
        with self._lock:
            rec = self._tokens.get(token)
            if rec is None:
                return None
            if rec["expires_at"] < time.time():
                self._tokens.pop(token, None)
                return None
            return dict(rec)

    def revoke(self, token: str) -> None:
        with self._lock:
            self._tokens.pop(token, None)


class SessionStore:
    """测试会话：按 (hostId, clientSessionId) 幂等。"""

    def __init__(self, ttl: int = SESSION_TTL):
        self.ttl = int(ttl)
        self._by_token: Dict[str, dict] = {}
        self._by_key: Dict[Tuple[str, str], str] = {}
        self._lock = threading.Lock()

    def create(self, tester: str, host_id: str, client_session_id: str,
               test_item: str) -> dict:
        key = (host_id, client_session_id)
        with self._lock:
            old_token = self._by_key.get(key)
            if old_token:
                rec = self._by_token.get(old_token)
                if rec is not None:
                    return {**rec, "duplicate": True}
            token = secrets.token_urlsafe(32)
            rec = {
                "testSessionId": f"ts_{uuid.uuid4().hex}",
                "testSessionToken": token,
                "tester": tester,
                "hostId": host_id,
                "clientSessionId": client_session_id,
                "testItem": test_item,
                "expiresAt": _iso(time.time() + self.ttl),
                "expires_at": time.time() + self.ttl,
            }
            self._by_token[token] = rec
            self._by_key[key] = token
            return {**rec, "duplicate": False}

    def verify(self, token: str) -> Optional[dict]:
        if not token:
            return None
        with self._lock:
            rec = self._by_token.get(token)
            if rec is None or rec["expires_at"] < time.time():
                if rec is not None:
                    self._by_token.pop(token, None)
                return None
            return dict(rec)


class RunStore:
    """测试日志落盘：uploads/<YYYYmmdd>/<tester>_<serial>_<clientLogId>.{json,gz}。"""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._seen: Dict[str, str] = {}       # clientLogId → rawSha256

    def get(self, client_log_id: str) -> Optional[dict]:
        suffix = f"_{client_log_id}.json"
        for p in self.root.glob(f"*/*{suffix}"):
            if p.name.endswith(suffix):
                try:
                    return json.loads(p.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    return None
        return None

    def save(self, metadata: dict, gz: bytes, tester: str) -> Tuple[str, dict]:
        cid = str(metadata["clientLogId"])
        sha = hashlib.sha256(gz).hexdigest()
        with self._lock:
            if cid not in self._seen:
                existing = self.get(cid)
                if existing:
                    self._seen[cid] = str(existing.get("rawSha256") or "")
            if cid in self._seen:
                if self._seen[cid] != sha:
                    return "conflict", {}
                return "duplicate", self.get(cid) or {}
            day = datetime.now().strftime("%Y%m%d")
            sub = self.root / day
            sub.mkdir(parents=True, exist_ok=True)
            safe_user = re.sub(r"[^0-9A-Za-z_-]+", "_", tester) or "user"
            serial = re.sub(r"[^0-9A-Za-z_.-]+", "_",
                            str(metadata.get("deviceSerial") or "unknown"))
            base = f"{safe_user}_{serial}_{cid}"
            payload = dict(metadata)
            payload["receivedAt"] = _iso()
            payload["tester"] = tester
            meta_path = sub / f"{base}.json"
            gz_path = sub / f"{base}.jsonl.gz"
            meta_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
            gz_path.write_bytes(gz)
            with open(self.root / "index.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "receivedAt": payload["receivedAt"], "tester": tester,
                    "clientLogId": cid,
                    "deviceSerial": metadata.get("deviceSerial"),
                    "result": metadata.get("result"),
                    "path": str(meta_path),
                }, ensure_ascii=False) + "\n")
            self._seen[cid] = sha
            return "created", payload


# ═════════════════════════════════════════════════════════════════════════════
#  HTTP handler
# ═════════════════════════════════════════════════════════════════════════════
class AuthHandler(BaseHTTPRequestHandler):
    server_version = "LitearmMockServer/0.2"

    def _stores(self):
        return (self.server.users_store, self.server.tokens,
                self.server.sessions, self.server.runs, self.server.fail_lock)

    def log_message(self, fmt, *args):          # 不打印密码/token；只留方法+路径
        try:
            print(f"[mock-server] {self.command} {self.path}")
        except Exception:                       # noqa: BLE001
            pass

    # ── 公共 ────────────────────────────────────────────────────────────────
    def _json(self, status: int, payload: dict, headers: Optional[dict] = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: int, code: str, message: str,
               headers: Optional[dict] = None) -> None:
        self._json(status, {"ok": False, "error": {"code": code,
                                                   "message": message}}, headers)

    def _read_body(self, limit: int = MAX_BODY) -> bytes:
        try:
            n = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > limit:
            raise ValueError("请求体为空或过大")
        return self.rfile.read(n)

    def _read_json(self) -> dict:
        raw = self._read_body()
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    def _bearer(self) -> str:
        hdr = self.headers.get("Authorization", "")
        return hdr[7:].strip() if hdr.lower().startswith("bearer ") else ""

    # ── 路由 ────────────────────────────────────────────────────────────────
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/health":
            return self._json(200, {"ok": True, "service": "litearm-mock-server"})
        if path == "/api/v1/product-models":
            return self._product_models()
        m = re.fullmatch(r"/api/v1/test-runs/([0-9A-Za-z_-]+)", path)
        if m:
            return self._get_run(m.group(1))
        self._error(404, "NOT_FOUND", "not found")

    def do_POST(self):
        path = self.path.split("?")[0]
        if path == "/api/v1/auth/login":
            return self._login()
        if path == "/api/v1/test-sessions":
            return self._create_session()
        if path == "/api/v1/test-runs":
            return self._upload_run()
        self._error(404, "NOT_FOUND", "not found")

    # ── 登录 ────────────────────────────────────────────────────────────────
    def _login(self):
        users, tokens, _sessions, _runs, fail_lock = self._stores()
        try:
            data = self._read_json()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, "BAD_REQUEST", str(exc))
        username = str(data.get("username", ""))
        password = str(data.get("password", ""))
        key = f"{username}|{self.client_address[0]}"
        with fail_lock["lock"]:
            rec = fail_lock["data"].get(key, [0, 0.0])
            if rec[1] > time.time():
                left = int(rec[1] - time.time()) + 1
                return self._error(429, "RATE_LIMITED",
                                   f"失败次数过多，请 {left}s 后再试",
                                   {"Retry-After": left})
        user = users.verify(username, password)
        if user is None:
            with fail_lock["lock"]:
                rec = fail_lock["data"].get(key, [0, 0.0])
                rec[0] += 1
                if rec[0] >= FAIL_LIMIT:
                    rec = [0, time.time() + FAIL_LOCK_S]
                fail_lock["data"][key] = rec
            return self._error(401, "INVALID_CREDENTIALS", "用户名或密码错误")
        with fail_lock["lock"]:
            fail_lock["data"].pop(key, None)
        token, ttl = tokens.issue(user)
        self._json(200, {
            "ok": True,
            "token": token,
            "expiresIn": ttl,
            "user": {
                "id": user["id"],
                "username": user["username"],
                "displayName": user["display_name"],
                "role": user["role"],
            },
        })

    # ── 产品型号目录 ────────────────────────────────────────────────────────
    def _product_models(self):
        _users, tokens, _sessions, _runs, _fl = self._stores()
        if tokens.verify(self._bearer()) is None:
            return self._error(401, "AUTH_REQUIRED", "未登录或登录已过期")
        models = getattr(self.server, "product_models", None)
        if models is None:
            return self._error(404, "NOT_FOUND", "not found")
        self._json(200, {
            "ok": True,
            "models": [{"id": f"pm_{i + 1}", "name": name}
                       for i, name in enumerate(sorted(models))],
        })

    # ── 测试会话 ────────────────────────────────────────────────────────────
    def _create_session(self):
        _users, tokens, sessions, _runs, _fl = self._stores()
        who = tokens.verify(self._bearer())
        if who is None:
            return self._error(401, "AUTH_REQUIRED", "未登录或登录已过期")
        try:
            data = self._read_json()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, "BAD_REQUEST", str(exc))
        host_id = str(data.get("hostId") or "")
        csid = str(data.get("clientSessionId") or "")
        item = str(data.get("testItem") or "")
        if not (1 <= len(host_id) <= 64) or not csid or not item:
            return self._error(422, "VALIDATION_ERROR",
                               "hostId/clientSessionId/testItem 不合法")
        rec = sessions.create(who["username"], host_id, csid, item)
        self._json(200, {
            "ok": True,
            "testSessionId": rec["testSessionId"],
            "testSessionToken": rec["testSessionToken"],
            "expiresAt": rec["expiresAt"],
            "duplicate": bool(rec.get("duplicate")),
        })

    # ── 上传测试记录 ────────────────────────────────────────────────────────
    def _upload_run(self):
        _users, _tokens, sessions, runs, _fl = self._stores()
        sess = sessions.verify(self._bearer())
        if sess is None:
            return self._error(401, "TEST_SESSION_INVALID",
                               "测试会话无效或已过期")
        ctype = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in ctype:
            return self._error(415, "UNSUPPORTED_MEDIA_TYPE",
                               "需要 multipart/form-data")
        try:
            body = self._read_body()
        except ValueError as exc:
            return self._error(413, "PAYLOAD_TOO_LARGE", str(exc))
        metadata, gz = _parse_multipart(ctype, body)
        if metadata is None or gz is None:
            return self._error(422, "VALIDATION_ERROR", "缺少 metadata 或 raw 分段")
        missing = [k for k in REQUIRED_METADATA if k not in metadata]
        if missing:
            return self._error(422, "VALIDATION_ERROR",
                               "缺少字段：" + ", ".join(missing))
        if not UUID_RE.fullmatch(str(metadata.get("clientLogId") or "")):
            return self._error(400, "INVALID_REQUEST",
                               "clientLogId 必须是 UUID")
        if str(metadata.get("testSessionId")) != sess["testSessionId"]:
            return self._error(400, "TEST_SESSION_MISMATCH",
                               "metadata.testSessionId 与会话令牌不一致")
        # 与真实服务端同一条判据：上传的 testItem 必须与会话逐字一致。
        if (str(sess.get("testItem") or "")
                and str(metadata.get("testItem") or "") != str(sess["testItem"])):
            return self._error(400, "VALIDATION_ERROR", "测试项与测试会话不一致")
        if len(json.dumps(metadata, ensure_ascii=False).encode("utf-8")) > MAX_METADATA:
            return self._error(413, "METADATA_TOO_LARGE", "元数据超过 2 MiB")
        if len(gz) > MAX_RAW:
            return self._error(413, "PAYLOAD_TOO_LARGE", "压缩日志超过 50 MiB")
        try:
            raw = gzip.decompress(gz)
        except (OSError, EOFError):
            return self._error(422, "VALIDATION_ERROR", "raw 不是合法 gzip")
        sha = hashlib.sha256(gz).hexdigest()
        if sha != str(metadata.get("rawSha256")):
            return self._error(422, "HASH_MISMATCH", "rawSha256 不一致")
        if int(metadata.get("rawBytes") or -1) != len(gz):
            return self._error(422, "VALIDATION_ERROR", "rawBytes 不一致")
        if int(metadata.get("rawUncompressedBytes") or -1) != len(raw):
            return self._error(422, "VALIDATION_ERROR", "rawUncompressedBytes 不一致")
        if metadata.get("result") not in ("PASS", "FAIL", "ABORTED"):
            return self._error(422, "VALIDATION_ERROR", "result 不合法")
        if str(metadata.get("startedAt") or "") > str(metadata.get("endedAt") or ""):
            return self._error(422, "VALIDATION_ERROR", "startedAt 晚于 endedAt")

        state, payload = runs.save(metadata, gz, sess["tester"])
        if state == "conflict":
            return self._error(409, "IDEMPOTENCY_CONFLICT",
                               "同一 clientLogId 内容不同")
        self._json(200, {
            "ok": True,
            "logId": str(payload.get("logId") or f"log_{metadata['clientLogId']}"),
            "clientLogId": str(metadata["clientLogId"]),
            "duplicate": state == "duplicate",
            "receivedAt": payload.get("receivedAt") or _iso(),
            "rawSha256": sha,
        })

    def _get_run(self, client_log_id: str):
        _users, _tokens, sessions, runs, _fl = self._stores()
        sess = sessions.verify(self._bearer())
        if sess is None:
            return self._error(401, "TEST_SESSION_INVALID", "测试会话无效")
        rec = runs.get(client_log_id)
        if rec is None:
            return self._error(404, "NOT_FOUND", "没有该日志")
        self._json(200, {"ok": True, "log": rec})


def _parse_multipart(ctype: str, body: bytes) -> tuple[Optional[dict], Optional[bytes]]:
    try:
        msg = BytesParser(policy=email_policy).parsebytes(
            b"Content-Type: " + ctype.encode("utf-8") + b"\r\n"
            b"MIME-Version: 1.0\r\n\r\n" + body)
    except Exception:                            # noqa: BLE001
        return None, None
    if not msg.is_multipart():
        return None, None
    metadata = None
    raw = None
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        payload = part.get_payload(decode=True) or b""
        if name == "metadata":
            try:
                metadata = json.loads(payload.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return None, None
        elif name == "raw":
            raw = payload
    return metadata, raw


# ═════════════════════════════════════════════════════════════════════════════
#  服务封装
# ═════════════════════════════════════════════════════════════════════════════
def create_server(users_path, upload_dir, host="127.0.0.1", port=8765,
                  product_models=None):
    """建一个 ThreadingHTTPServer；port=0 时由系统分配（测试用）。

    `product_models` 为 None 时不提供型号目录端点（返回 404），保持与旧版
    服务端兼容；传入名称列表则按启用目录返回。
    """
    srv = ThreadingHTTPServer((host, int(port)), AuthHandler)
    srv.daemon_threads = True
    srv.users_store = UsersStore(users_path)
    srv.tokens = TokenStore()
    srv.sessions = SessionStore()
    srv.runs = RunStore(upload_dir)
    srv.fail_lock = {"lock": threading.Lock(), "data": {}}
    srv.product_models = (None if product_models is None
                          else sorted({str(x) for x in product_models if str(x)}))
    return srv


class MockAuthServer:
    """进程内线程版占位服务。start()/stop() 幂等。"""

    def __init__(self, users_path, upload_dir, host="127.0.0.1", port=8765,
                 product_models=None):
        self.users_path = users_path
        self.upload_dir = upload_dir
        self.host = host
        self.port = int(port)
        self.product_models = product_models
        self._srv = None
        self._thread = None

    @property
    def url(self) -> str:
        host, port = self._srv.server_address[:2] if self._srv else (self.host, self.port)
        return f"http://{host}:{port}"

    def start(self):
        if self._srv is not None:
            return self
        self._srv = create_server(self.users_path, self.upload_dir,
                                  self.host, self.port,
                                  product_models=self.product_models)
        self._thread = threading.Thread(target=self._srv.serve_forever,
                                        kwargs={"poll_interval": 0.2},
                                        daemon=True, name="mock-server")
        self._thread.start()
        return self

    def stop(self):
        if self._srv is None:
            return
        try:
            self._srv.shutdown()
        except Exception:                       # noqa: BLE001
            pass
        try:
            self._srv.server_close()
        except Exception:                       # noqa: BLE001
            pass
        self._srv = None
        self._thread = None


def main(argv=None) -> int:
    import argparse
    here = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description="LiteArm 占位产线服务器 /api/v1")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--users", default=str(here / "users.json"))
    ap.add_argument("--upload-dir", default=str(here / "uploads"))
    ap.add_argument("--product-models", default="",
                    help="逗号分隔的启用产品型号；空 = 不提供型号目录端点")
    a = ap.parse_args(argv)

    models = [x.strip() for x in a.product_models.split(",") if x.strip()]
    srv = create_server(a.users, a.upload_dir, a.host, a.port,
                        product_models=models or None)
    host, port = srv.server_address[:2]
    print(f"[mock-server] 监听 http://{host}:{port}  users={a.users}  uploads={a.upload_dir}")
    try:
        srv.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
