# -*- coding: utf-8 -*-
"""激活服务（`act.nexform.tech`）的客户端，以及凭据（`lic.json`）的解析。

出厂流程里「开始测试」要按设备 UID 去公网领一份厂商预置的凭据，再通过
`CMD_ACTIVATE 0x3F` 写进板子。本模块只做两件事，各自能单独测：

* :func:`parse_license` —— 凭据的**唯一**解析点：在线领回来的凭据也走这里
  ⇒「格式」只有一份实现，不会漂。
* :func:`request_license` —— 往激活服务 POST 一次注册信息，拿回这台机器的凭据。

⚠ 逻辑逐字取自 litearm-studio 的 daemon（`litearm_studio_daemon/activation.py`），
但**只依赖标准库**：本工程不 import studio 的源码路径，也不引第三方 HTTP 客户端。

⚠ 密钥不在这里，也不该在：服务端只是**按 UID 存取**厂商离线签好的凭据，它签不了新的。
"""
from __future__ import annotations

import json
import re
import unicodedata
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, Optional, Tuple

#: 生产地址。连不上就如实报「连不上」——**不要**改成「先假装成功」，那会让现场拿着
#: 一个没生效的授权去开机器。
PRODUCTION_ACTIVATION_URL = "https://act.nexform.tech"

#: 服务路径 —— 契约里的一部分。
ACTIVATION_PATH = "/api/v1/license"

#: 凭据文件自身的版本（`lic.json` 的 `format` 字段）。认不出的版本要**拒绝并说清楚**，
#: 不能猜着解析：猜错的结果是把一台机器写成「已激活」或写坏授权记录。
LICENSE_FORMAT = 1

#: 同意书文案的版本号。用户同意的是**某一版文案**，将来文案改了靠它区分。
CONSENT_TEXT_VERSION = "draft-4"

#: 随包内置的注册联系人。产物默认用它，**不依赖任何外部配置文件**；
#: 现场要换联系人/服务地址时，用 NEXFORM_BENCH_PRODUCTION_CONFIG 指向
#: 自己的 production.yaml 覆盖（可选，不是必需）。
EMBEDDED_CONTACT = {
    "name": "shilei",
    "phone": "15257982378",
    "organization": "111111",
    "wechatId": "",
    "email": "3100489818@qq.com",
    "region": "1111",
    "industry": "",
    "purpose": "",
}

#: 随请求上报的版本号（不采集主机名/内网地址）。
EMBEDDED_DIAGNOSTICS = {
    "studio": "nexform-bench",
    "sdk": "litearm-python",
    "firmware": "",
}

#: 一次请求的上限与超时。激活是**人等着**的动作，超时要短到操作员不会以为界面卡死。
REQUEST_TIMEOUT_S = 10.0
MAX_RESPONSE_BYTES = 64 * 1024

_U32_MAX = 0xFFFFFFFF

#: 设备 UID 的形态：24 位小写十六进制（与 SDK 的 `LicenseInfo.uid_hex` 一致）。
_UID_RE = re.compile(r"[0-9a-f]{24}")

#: `LicenseFileError.reason` 里哪些要**原样**透给用户 —— 判据是「这个短码能不能指出
#: 下一步动作」：能指出的透出，指不出的归成 `bad_response`。
_TRANSPARENT_LICENSE_REASONS = frozenset({"unsupported_format", "uid_mismatch"})


class LicenseFileError(Exception):
    """凭据文件本身不合法（不是 JSON / 缺字段 / 字段不对 / 不是这台机器的）。

    `reason` 是给日志/失败归类用的短码，`str(e)` 是给人看的一句话。
    """

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


class ActivationError(Exception):
    """激活服务这一侧的问题，或这次提交本身不成立（未同意 / UID 不对）。"""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


# --------------------------------------------------------------------------- 凭据文件

def _hex_bytes(value: Any, n: int, field: str) -> bytes:
    if not isinstance(value, str):
        raise LicenseFileError("bad_field", f"{field} 必须是十六进制字符串")
    text = value.strip().lower()
    if len(text) != n * 2:
        raise LicenseFileError("bad_field", f"{field} 需 {n * 2} 位十六进制, 给的是 {len(text)} 位")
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
    """凭据文件（dict 或 JSON 文本）→ `Arm.activate()` 要的四个参数。

    返回 `{"cust_id", "issued", "flags", "mac"(bytes), "uid"}`。

    ⚠ 判据一律**显式且严格**：缺字段、类型不对、`format` 认不出、`flags` 留了保留位，
    统统拒绝并指出是哪个字段。折叠成一句「凭据无效」会让现场没法自助排查。
    """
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
        # ⚠ 不猜：版本比本上位机新时，猜着解析可能把授权记录写坏。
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


# --------------------------------------------------------------------------- 服务请求

#: 注册表单的规则表 —— **逐项对应激活网站的那张表**。
#: 网站是权威：它才是签发的那一端，字段和判据都以它为准。
#:
#: 每项: (字段, 必填, 最短, 最长)。`None` = 这一侧不设该长度判据。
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

#: 必填字段。
CONTACT_FIELDS: Tuple[str, ...] = tuple(f for f, required, _, _ in _CONTACT_RULES if required)

#: 格式判据 —— 与网站 `validation.ts` 的正则逐字相同。
_PHONE_RE = re.compile(r"1[3-9]\d{9}")
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")

#: 姓名里额外允许的符号；其余只许文字（含 CJK）与组合音标 —— 数字与其它标点一律不许。
_NAME_PUNCT = frozenset("·・‧’'- \u3000")


def _is_person_name(text: str) -> bool:
    """姓名：只含文字 / 组合音标 / 常见姓名符号。⚠ 与网站同一判据，不许数字。"""
    return all(
        ch in _NAME_PUNCT or ch.isalpha() or unicodedata.category(ch).startswith("M")
        for ch in text
    )


def validate_contact(contact: dict) -> Dict[str, str]:
    """注册表单 → 请求里的 `contact`（**八个字段都在这里判**：缺 / 超长 / 格式）。

    `reason` 是失败归类用的短码：`missing_contact`(缺必填)、`contact_too_long`、
    `bad_name`、`bad_phone`、`bad_email`。
    """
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

    # 消息里带上字段名（方便日志定位），但**不回显填的值** —— 那是个人信息，没必要多抄一份。
    if not _PHONE_RE.fullmatch(values["phone"]):
        raise ActivationError("bad_phone", "字段 phone 格式不正确: 需为 11 位手机号")
    if not _EMAIL_RE.fullmatch(values["email"]):
        raise ActivationError("bad_email", "字段 email 格式不正确: 例如 name@example.com")
    if not _is_person_name(values["name"]):
        raise ActivationError("bad_name", "字段 name 格式不正确: 只允许文字 (2-32 字), 不能含数字")
    return values


def build_request(payload: dict) -> dict:
    """界面/配置提供的内容 → 发给激活服务的请求体（**这一层是最终门禁**）。

    ⚠ **同意在这里判**：隐私政策里写的是「用户同意后才发送」，判据必须在唯一持有链路
    的那一层。

    ⚠ **不采信调用方填的 UID 内容**：调用方会用设备回读的 UID 覆盖/核对它，这里只判格式。
    """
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
            # ⚠ 只有**一份**同意：它覆盖下面列出的每一项，包括 diagnostics。
            "granted": True,
            # ⚠ 记的是**文案版本**：将来同意书改了，靠它区分「他当时同意的是哪一版」。
            "text_version": CONSENT_TEXT_VERSION,
        },
        # 内容是版本号 —— 内网地址/主机名**刻意不采集**。
        "diagnostics": {
            key: str(diag.get(key) or "")[:64] for key in ("studio", "sdk", "firmware")
        },
    }
    code = payload.get("code")
    if isinstance(code, str) and code.strip():
        # 预留：订单号/激活码那一层如果启用，站点直接读这个字段。
        request["code"] = code.strip()[:200]
    return request


def _post_json(url: str, payload: dict, timeout: float) -> Tuple[int, bytes]:
    """标准库的 HTTPS POST —— **刻意不引第三方 HTTP 客户端**。

    `ssl` 走系统默认信任库；Windows 上 Python 也会加载系统证书，不需要 `certifi`。
    """
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            # 只报「这是本上位机」，不带任何个人/设备信息 —— 个人信息都在 body 里，已同意过。
            "User-Agent": "litearm-production-host",
        })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:   # noqa: S310 - 地址由本包配置决定
            return int(resp.status), resp.read(MAX_RESPONSE_BYTES)
    except urllib.error.HTTPError as e:                              # 4xx/5xx 也是应答，交给上层归类
        try:
            return int(e.code), e.read(MAX_RESPONSE_BYTES)
        finally:
            e.close()


def _service_error(status: int, body: bytes) -> ActivationError:
    """把服务端的错误应答折成带 `reason` 的异常 —— 能说清就说清，说不清就如实说。"""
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
             "maintenance", "code_required",
             # ⚠ 网站对「请求本身不成立」回的就是它（体积过大 / JSON 坏 / 注册信息不合规）。
             #   不认它 = 把「你的注册信息被拒」说成「服务器出错了」，两者的下一步动作不同。
             "invalid_request"}
    reason = code if code in known else "server"
    detail = message or f"激活服务返回 HTTP {status}"
    return ActivationError(reason, f"{detail} (HTTP {status})")


def request_license(base_url: str, request: dict, *, timeout: float = REQUEST_TIMEOUT_S,
                    post: Callable[[str, dict, float], Tuple[int, bytes]] = _post_json,
                    expected_uid: Optional[str] = None) -> Dict[str, Any]:
    """提交注册信息，拿回这台机器的凭据（已按 `parse_license` 解析）。

    `post` 可注入 —— 测试用它替换掉真网络，于是这条路径的用例不需要联网。
    """
    if not base_url:
        raise ActivationError("unconfigured", "未配置激活服务地址")
    url = base_url.rstrip("/") + ACTIVATION_PATH
    try:
        status, body = post(url, request, timeout)
    except ActivationError:
        raise
    except urllib.error.URLError as e:
        raise ActivationError("unreachable", f"连不上激活服务: {e.reason}") from None
    except OSError as e:
        raise ActivationError("unreachable", f"连不上激活服务: {e}") from None

    if not 200 <= status < 300:
        raise _service_error(status, body)
    try:
        doc = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        raise ActivationError("bad_response", "激活服务返回的不是合法 JSON") from None
    # ⚠ 领回来的文件也要**过同一道解析**，且核对 UID：服务端发错文件时，本地就能拦下。
    try:
        return parse_license(doc, expected_uid=expected_uid)
    except LicenseFileError as e:
        # ⚠ 两个短码要**原样透出**（升级上位机 / 找供应商核对），其余归成「应答不可用」。
        reason = e.reason if e.reason in _TRANSPARENT_LICENSE_REASONS else "bad_response"
        raise ActivationError(reason, f"激活服务返回的凭据不可用: {e}") from None


# ===========================================================================
# 设备侧：连接 → 领凭据 → 0x3F 写入 → 回读
#
# 这一段原来在 `tools/activation/activate.py` 里、依赖产线上位机 checkout 和系统
# Python。现在放进随包的包内：前置钩子直接调用它，不再需要外部仓库/解释器。
# ===========================================================================

import os
import time
from pathlib import Path
from typing import Callable, List, Optional

DeviceLog = Callable[[str, str], None]


def _noop_log(_level: str, _text: str) -> None:
    return None


def _import_litearm(sdk_paths: List[str]):
    """按与测试项相同的优先级找到随包的 litearm。"""
    import sys

    from .paths import data_root

    candidates: List[Path] = []
    env = os.environ.get("NEXFORM_BENCH_SDK_PATHS", "").strip()
    if env:
        candidates.extend(Path(p).expanduser() for p in env.split(os.pathsep) if p.strip())
    candidates.extend(Path(p).expanduser() for p in (sdk_paths or []) if str(p).strip())
    candidates.append(data_root() / "sdk" / "litearm-python" / "src")

    for path in candidates:
        if path.is_dir() and str(path) not in sys.path:
            sys.path.insert(0, str(path))
    import litearm  # type: ignore
    return litearm


def _resolve_port(litearm, configured: str) -> str:
    text = str(configured or "").strip()
    if text:
        if not Path(text).exists():
            raise ActivationError("port_missing", f"配置的串口不存在：{text}")
        return text
    found = litearm.find_cdc_port() or ""
    if not found:
        raise ActivationError(
            "port_missing",
            "未找到 STM32 CDC（1d50:606f）；检查 USB 线/供电，"
            "或在 config/hardware.yaml 的 arm.port 指定")
    return found


def _load_credential(*, uid: str, license_file: Optional[Path],
                     config_path: Optional[Path],
                     timeout: float) -> Tuple[Dict[str, Any], str]:
    if license_file is not None:
        try:
            raw = Path(license_file).read_text(encoding="utf-8")
        except OSError as exc:
            raise LicenseFileError("io", f"读不了凭据文件 {license_file}：{exc}") from None
        return parse_license(raw, expected_uid=uid), f"本地凭据 {license_file}"

    from .production_config import load_production_config

    cfg = load_production_config(config_path)
    request = build_request({
        "uid": uid,
        "contact": cfg.contact,
        "consent": {"granted": True, "text_version": cfg.consent_text_version},
        "diagnostics": cfg.diagnostics,
    })
    return (request_license(cfg.activation_url, request, timeout=timeout,
                            expected_uid=uid),
            f"云端 {cfg.activation_url}")


def run_activation(*, port: str = "", license_file=None, config_path=None,
                   force: bool = False, disable_if_enabled: bool = False,
                   sdk_paths: Optional[List[str]] = None,
                   timeout: float = REQUEST_TIMEOUT_S,
                   log: Optional[DeviceLog] = None) -> Dict[str, Any]:
    """读 0x2F → 领凭据 → 确认未使能 → 0x3F → 回读。

    返回 `{"ok", "detail", ...}`；失败也返回，不把异常抛给调用方（钩子只看得懂结果）。
    """
    emit = log or _noop_log

    def fail(reason: str, detail: str) -> Dict[str, Any]:
        emit("error", detail)
        return {"ok": False, "reason": reason, "detail": detail}

    try:
        litearm = _import_litearm(list(sdk_paths or []))
    except Exception as exc:                     # noqa: BLE001
        return fail("sdk", f"加载 litearm 失败：{exc.__class__.__name__}: {exc}")

    try:
        resolved = _resolve_port(litearm, port)
    except ActivationError as exc:
        return fail(getattr(exc, "reason", "port"), str(exc))

    emit("info", f"串口：{resolved}")
    try:
        arm = litearm.Arm(port=resolved).connect()
    except Exception as exc:                     # noqa: BLE001
        return fail("connect", f"连接 {resolved} 失败：{exc}")

    result: Dict[str, Any] = {"ok": False, "port": resolved}
    try:
        try:
            info = arm.license(timeout=2.0)
        except Exception as exc:                 # noqa: BLE001
            return fail("license_read", f"读取授权记录（0x2F）失败：{exc}")
        uid = info.uid_hex
        result.update({"uid": uid, "state": int(info.state)})
        emit("info", f"UID {uid}，{info.state_name}（state={info.state}）")
        if info.activated and not force:
            result.update({"ok": True, "detail": "设备已激活，无需重复写入",
                           "cust_id": int(info.cust_id),
                           "issued": int(info.issued)})
            emit("ok", f"设备已激活：cust_id={info.cust_id}，issued={info.issued}")
            return result

        try:
            lic, source = _load_credential(
                uid=uid,
                license_file=Path(license_file).expanduser() if license_file else None,
                config_path=Path(config_path).expanduser() if config_path else None,
                timeout=timeout)
        except ActivationError as exc:
            return fail(getattr(exc, "reason", "credential"), str(exc))
        except LicenseFileError as exc:
            return fail(getattr(exc, "reason", "credential"), str(exc))
        except Exception as exc:                 # noqa: BLE001
            return fail("credential", f"{exc.__class__.__name__}: {exc}")
        emit("info", f"凭据来源：{source}（cust_id={lic['cust_id']}，"
                     f"issued={lic['issued']}）")

        state = None
        try:
            state = arm.get_state(refresh=True, timeout=1.0).value
        except Exception as exc:                 # noqa: BLE001
            emit("warn", f"读取状态帧失败：{exc}（继续，写激活由固件门禁兜底）")
        if state is not None and getattr(state, "enabled", False):
            if not disable_if_enabled:
                return fail(
                    "enabled",
                    "机械臂处于使能状态，拒绝写激活。请先支撑住机械臂并手动失能，"
                    "或把 lifecycle.activation.disable_if_enabled 设为 true"
                    "（有负载会下垂）。")
            emit("warn", "机械臂已使能，按配置先失能；请确认已支撑。")
            try:
                arm.disable()
                time.sleep(0.3)
                state = arm.get_state(refresh=True, timeout=1.0).value
            except Exception as exc:             # noqa: BLE001
                return fail("disable", f"失能失败：{exc}")
            if state is not None and getattr(state, "enabled", False):
                return fail("disable", "disable 后仍报告 enabled，拒绝写激活")

        try:
            arm.activate(cust_id=int(lic["cust_id"]),
                         issued=int(lic["issued"]),
                         flags=int(lic.get("flags") or 0),
                         mac=lic["mac"])
        except Exception as exc:                 # noqa: BLE001
            # 固件把「已存在 / MAC 不符 / 写失败 / 密钥坏」都折成 ERR{0x3F,0x02}；
            # SDK 已在 0x02 时回读过一次。这里再读一次，至少把状态和已有记录带给现场。
            try:
                after = arm.license(timeout=2.0)
                detail = (f"写入激活（0x3F）失败：{exc}；回读 state={after.state}"
                          f"（{after.state_name}），cust_id={after.cust_id}，"
                          f"issued={after.issued}")
            except Exception:                    # noqa: BLE001
                detail = f"写入激活（0x3F）失败：{exc}"
            return fail("activate", detail)

        try:
            after = arm.license(timeout=2.0)
        except Exception as exc:                 # noqa: BLE001
            return fail("verify", f"写入后回读失败：{exc}")
        if not after.activated:
            return fail("verify", f"写入后仍为 {after.state_name}（state={after.state}）")
        result.update({"ok": True, "detail": "激活完成", "state": int(after.state),
                       "cust_id": int(after.cust_id), "issued": int(after.issued)})
        emit("ok", f"激活成功：cust_id={after.cust_id}，state={after.state}")
        return result
    finally:
        try:
            arm.close()
        except Exception:                        # noqa: BLE001
            pass
