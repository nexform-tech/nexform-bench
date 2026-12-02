# -*- coding: utf-8 -*-
"""激活服务客户端与凭据（``lic.json``）解析。

只做两件事：

* :func:`parse_license` —— 凭据的**唯一**解析点，在线领回的凭据也走这里；
* :func:`request_license` —— 往激活服务 POST 注册信息，拿回本机凭据。

只依赖标准库。凭据文件版本认不出、字段缺失/类型不对、UID 不匹配都**拒绝**
并指出字段：猜着解析可能把一台机器写成「已激活」或写坏授权记录。
"""
from __future__ import annotations

import json
import re
import unicodedata
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, Optional, Tuple

#: 生产地址；连不上就如实报错，绝不假装成功。
PRODUCTION_ACTIVATION_URL = "https://act.nexform.tech"
ACTIVATION_PATH = "/api/v1/license"

#: 凭据文件格式版本。认不出就拒绝，请升级上位机。
LICENSE_FORMAT = 1
CONSENT_TEXT_VERSION = "draft-4"

REQUEST_TIMEOUT_S = 10.0
MAX_RESPONSE_BYTES = 64 * 1024
_U32_MAX = 0xFFFFFFFF
_UID_RE = re.compile(r"[0-9a-f]{24}")
_TRANSPARENT_LICENSE_REASONS = frozenset({"unsupported_format", "uid_mismatch"})


class LicenseFileError(Exception):
    """凭据文件本身不合法。``reason`` 是日志/失败归类短码。"""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


class ActivationError(Exception):
    """激活服务问题，或本次提交本身不成立。"""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


# ── 凭据文件 ────────────────────────────────────────────────────────────────
def _hex_bytes(value: Any, n: int, field: str) -> bytes:
    if not isinstance(value, str):
        raise LicenseFileError("bad_field", f"{field} 必须是十六进制字符串")
    text = value.strip().lower()
    if len(text) != n * 2:
        raise LicenseFileError(
            "bad_field", f"{field} 需 {n * 2} 位十六进制, 给的是 {len(text)} 位")
    try:
        return bytes.fromhex(text)
    except ValueError:
        raise LicenseFileError("bad_field", f"{field} 含非十六进制字符") from None


def _uint(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise LicenseFileError("bad_field", f"{field} 必须是整数")
    if not 0 <= value <= _U32_MAX:
        raise LicenseFileError("bad_field", f"{field} 超出 u32 范围: {value}")
    return int(value)


def parse_license(raw: Any, *, expected_uid: Optional[str] = None) -> Dict[str, Any]:
    """凭据（dict 或 JSON 文本）→ ``Arm.activate()`` 的四个参数。"""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise LicenseFileError("not_json", "这不是一份凭据文件 (不是 JSON)") from None
    if not isinstance(raw, dict):
        raise LicenseFileError("not_json", "凭据文件的内容不是一个 JSON 对象")

    fmt = raw.get("format")
    if fmt is None:
        raise LicenseFileError("missing_field", "凭据文件缺少 format 字段")
    if fmt != LICENSE_FORMAT:
        raise LicenseFileError(
            "unsupported_format",
            f"凭据格式为 {fmt!r}, 当前上位机只认 {LICENSE_FORMAT} (请升级上位机)")

    for field in ("uid", "cust_id", "issued", "mac"):
        if field not in raw:
            raise LicenseFileError("missing_field", f"凭据文件缺少 {field} 字段")

    uid = _hex_bytes(raw["uid"], 12, "uid").hex()
    if expected_uid is not None and uid != expected_uid.strip().lower():
        raise LicenseFileError(
            "uid_mismatch",
            f"这份凭据是给 {uid} 的, 当前这台机器是 {expected_uid.strip().lower()}")

    flags = _uint(raw.get("flags", 0), "flags")
    if flags & ~0x1:
        raise LicenseFileError("bad_field", f"flags 只允许 bit0, 给的是 0x{flags:X}")

    return {
        "uid": uid,
        "cust_id": _uint(raw["cust_id"], "cust_id"),
        "issued": _uint(raw["issued"], "issued"),
        "flags": flags,
        "mac": _hex_bytes(raw["mac"], 16, "mac"),
    }


# ── 注册表单 ────────────────────────────────────────────────────────────────
#: 字段 (名称, 必填, 最短, 最长)；与激活网站的表单规则一致。
_CONTACT_RULES: Tuple[Tuple[str, bool, Optional[int], Optional[int]], ...] = (
    ("name", True, 2, 32),
    ("phone", True, None, None),
    ("organization", True, 1, 128),
    ("wechatId", False, None, 64),
    ("email", True, 1, 128),
    ("region", True, 1, 64),
    ("industry", False, None, 64),
    ("purpose", False, None, 500),
)
CONTACT_FIELDS: Tuple[str, ...] = tuple(
    f for f, required, _, _ in _CONTACT_RULES if required)
_PHONE_RE = re.compile(r"1[3-9]\d{9}")
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_NAME_PUNCT = frozenset("·・‧’'- 　")


def _is_person_name(text: str) -> bool:
    return all(
        ch in _NAME_PUNCT or ch.isalpha() or unicodedata.category(ch).startswith("M")
        for ch in text)


def validate_contact(contact: dict) -> Dict[str, str]:
    """注册表单 → 请求里的 ``contact``（缺/超长/格式都在这里判）。"""
    values: Dict[str, str] = {}
    for field, required, min_len, max_len in _CONTACT_RULES:
        raw = contact.get(field)
        if raw is None:
            raw = ""
        if not isinstance(raw, str):
            raise ActivationError("missing_contact", f"字段 {field} 必须是文本")
        text = raw.strip()
        if required and not text:
            raise ActivationError("missing_contact", f"缺少字段 {field}")
        if max_len is not None and len(text) > max_len:
            raise ActivationError("contact_too_long", f"字段 {field} 过长 (上限 {max_len} 字)")
        if text and min_len is not None and len(text) < min_len:
            raise ActivationError("missing_contact", f"字段 {field} 至少 {min_len} 字")
        values[field] = text

    # 消息只报字段名，不回显填的值（个人信息没必要多抄一份）。
    if not _PHONE_RE.fullmatch(values["phone"]):
        raise ActivationError("bad_phone", "字段 phone 格式不正确: 需为 11 位手机号")
    if not _EMAIL_RE.fullmatch(values["email"]):
        raise ActivationError("bad_email", "字段 email 格式不正确: 例如 name@example.com")
    if not _is_person_name(values["name"]):
        raise ActivationError("bad_name", "字段 name 格式不正确: 只允许文字 (2-32 字), 不能含数字")
    return values


def build_request(payload: dict) -> dict:
    """界面/配置提供的内容 → 发给激活服务的请求体（最终门禁）。"""
    uid = payload.get("uid")
    if not isinstance(uid, str) or not _UID_RE.fullmatch(uid.strip().lower()):
        raise ActivationError("bad_uid", "设备 UID 需为 24 位十六进制")

    consent = payload.get("consent")
    if not isinstance(consent, dict) or consent.get("granted") is not True:
        raise ActivationError("consent_required", "未同意《激活注册信息同意书》—— 请先阅读并同意")

    contact = payload.get("contact")
    if not isinstance(contact, dict):
        raise ActivationError("missing_contact", "缺少注册信息")

    diag = payload.get("diagnostics")
    diag = diag if isinstance(diag, dict) else {}

    request: Dict[str, Any] = {
        "uid": uid.strip().lower(),
        "contact": validate_contact(contact),
        "consent": {
            "granted": True,
            "text_version": CONSENT_TEXT_VERSION,
        },
        # 只采集版本号；内网地址/主机名刻意不采集。
        "diagnostics": {
            key: str(diag.get(key) or "")[:64] for key in ("studio", "sdk", "firmware")
        },
    }
    code = payload.get("code")
    if isinstance(code, str) and code.strip():
        request["code"] = code.strip()[:200]
    return request


def _post_json(url: str, payload: dict, timeout: float) -> Tuple[int, bytes]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            # 只说明是哪个客户端；个人信息都在 body 里，已同意过。
            "User-Agent": "nexform-bench",
        })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:   # noqa: S310
            return int(resp.status), resp.read(MAX_RESPONSE_BYTES)
    except urllib.error.HTTPError as exc:
        try:
            return int(exc.code), exc.read(MAX_RESPONSE_BYTES)
        finally:
            exc.close()


def _service_error(status: int, body: bytes) -> ActivationError:
    code = None
    message = ""
    try:
        doc = json.loads(body.decode("utf-8", "replace"))
        err = doc.get("error") if isinstance(doc, dict) else None
        if isinstance(err, dict):
            code = err.get("code")
            message = str(err.get("message") or "")
    except ValueError:
        pass
    known = {"not_found", "invalid_uid", "consent_required", "rate_limited",
             "maintenance", "code_required", "invalid_request"}
    reason = code if code in known else "server"
    detail = message or f"激活服务返回 HTTP {status}"
    return ActivationError(reason, f"{detail} (HTTP {status})")


def request_license(base_url: str, request: dict, *,
                    timeout: float = REQUEST_TIMEOUT_S,
                    post: Callable[[str, dict, float], Tuple[int, bytes]] = _post_json,
                    expected_uid: Optional[str] = None) -> Dict[str, Any]:
    """提交注册信息，拿回本机凭据（已按 :func:`parse_license` 解析）。"""
    if not base_url:
        raise ActivationError("unconfigured", "未配置激活服务地址")
    url = base_url.rstrip("/") + ACTIVATION_PATH
    try:
        status, body = post(url, request, timeout)
    except ActivationError:
        raise
    except urllib.error.URLError as exc:
        raise ActivationError("unreachable", f"连不上激活服务: {exc.reason}") from None
    except OSError as exc:
        raise ActivationError("unreachable", f"连不上激活服务: {exc}") from None

    if not 200 <= status < 300:
        raise _service_error(status, body)
    try:
        doc = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        raise ActivationError("bad_response", "激活服务返回的不是合法 JSON") from None
    try:
        return parse_license(doc, expected_uid=expected_uid)
    except LicenseFileError as exc:
        reason = exc.reason if exc.reason in _TRANSPARENT_LICENSE_REASONS else "bad_response"
        raise ActivationError(reason, f"激活服务返回的凭据不可用: {exc}") from None
