# -*- coding: utf-8 -*-
"""DXL360S 蓝牙（RFCOMM）状态与连通性检查 —— 纯标准库，不依赖 Qt。

界面用它做两件事：

- **管理**：列出系统里已配对的设备（`bluetoothctl devices`），供下拉选择；
- **状态**：先看当前解释器是否带 RFCOMM，再实际连一次配置的地址。

⚠ 配对本身不在这里做：那需要操作系统的蓝牙面板/交互式 `bluetoothctl`。
"""
from __future__ import annotations

import errno
import re
import socket
import subprocess

DEFAULT_CHANNEL = 1

_MAC_RE = re.compile(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}")


class BluetoothError(ValueError):
    """地址格式不对。"""


def normalize_mac(text: str) -> str:
    """规范化成 ``AA:BB:CC:DD:EE:FF``；空串原样返回（= 不用蓝牙）。"""
    value = str(text or "").strip().upper()
    if not value:
        return ""
    if not _MAC_RE.fullmatch(value):
        raise BluetoothError(
            f"蓝牙地址格式不对（应为 AA:BB:CC:DD:EE:FF）：{text!r}")
    return value


def rfcomm_capability() -> tuple[bool, str]:
    """当前解释器是否有 Bluetooth RFCOMM（构建时需 HAVE_BLUETOOTH）。"""
    if not hasattr(socket, "AF_BLUETOOTH") or \
            not hasattr(socket, "BTPROTO_RFCOMM"):
        return False, ("当前解释器不支持蓝牙 RFCOMM（构建时没启用 "
                       "HAVE_BLUETOOTH）；请用带蓝牙支持的 Python 构建")
    return True, "RFCOMM 可用"


def parse_devices(text: str) -> list[dict]:
    """解析 `bluetoothctl devices` 输出，返回 `[{mac, name}]`。"""
    out: list[dict] = []
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line.startswith("Device "):
            continue
        parts = line.split(None, 2)
        if len(parts) < 2:
            continue
        mac = parts[1].upper()
        if not _MAC_RE.fullmatch(mac):
            continue
        out.append({"mac": mac,
                    "name": (parts[2] if len(parts) > 2 else "").strip()})
    return out


def list_paired_devices(timeout: float = 3.0) -> tuple[list[dict], str]:
    """`bluetoothctl devices`。返回 `(设备, 错误说明)`；不抛异常。"""
    try:
        proc = subprocess.run(["bluetoothctl", "devices"],
                              capture_output=True, text=True,
                              timeout=max(0.5, float(timeout)))
    except FileNotFoundError:
        return [], "系统没有 bluetoothctl"
    except subprocess.TimeoutExpired:
        return [], "bluetoothctl 超时（蓝牙服务没起来？）"
    except OSError as exc:
        return [], f"调用 bluetoothctl 失败：{exc}"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        return [], f"bluetoothctl 返回 {proc.returncode}：{detail[:120]}"
    return parse_devices(proc.stdout), ""


def adapter_status(timeout: float = 3.0) -> dict:
    """`bluetoothctl show` 的关键字段：控制器地址、是否上电。"""
    out = {"controller": "", "powered": None, "detail": ""}
    try:
        proc = subprocess.run(["bluetoothctl", "show"],
                              capture_output=True, text=True,
                              timeout=max(0.5, float(timeout)))
    except FileNotFoundError:
        out["detail"] = "系统没有 bluetoothctl"
        return out
    except subprocess.TimeoutExpired:
        out["detail"] = "bluetoothctl 超时"
        return out
    except OSError as exc:
        out["detail"] = f"调用 bluetoothctl 失败：{exc}"
        return out
    for line in (proc.stdout or "").splitlines():
        text = line.strip()
        if text.startswith("Controller "):
            fields = text.split()
            out["controller"] = fields[1] if len(fields) > 1 else ""
        elif text.startswith("Powered:"):
            out["powered"] = text.split(":", 1)[1].strip().lower() == "yes"
    if proc.returncode != 0 and not out["controller"]:
        out["detail"] = (proc.stderr or proc.stdout or "").strip()[:120]
    return out


def probe(mac: str, *, channel: int = DEFAULT_CHANNEL,
          timeout: float = 4.0) -> dict:
    """实际连一次 RFCOMM 然后立刻断开。返回 `{ok, level, text}`。"""
    try:
        mac = normalize_mac(mac)
    except BluetoothError as exc:
        return {"ok": False, "level": "error", "text": str(exc)}
    if not mac:
        return {"ok": False, "level": "warn", "text": "未填写蓝牙地址"}
    supported, detail = rfcomm_capability()
    if not supported:
        return {"ok": False, "level": "error", "text": detail}

    sock = None
    try:
        sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM,
                             socket.BTPROTO_RFCOMM)
        sock.settimeout(max(0.5, float(timeout)))
        sock.connect((mac, int(channel)))
        return {"ok": True, "level": "ok",
                "text": f"已连通 {mac}（通道 {channel}）"}
    except OSError as exc:
        return {"ok": False, "level": "error",
                "text": f"连接 {mac} 失败：{_friendly(exc)}"}
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def _friendly(exc: OSError) -> str:
    code = getattr(exc, "errno", None)
    table = {}
    for name, text in (
            ("EBUSY", "设备忙（上一次连接还没释放，稍后再试）"),
            ("EHOSTDOWN", "设备不在线（确认 DXL 已上电）"),
            ("EHOSTUNREACH", "主机不可达（未配对或超出范围）"),
            ("ECONNREFUSED", "连接被拒（通道不对，或设备没在监听）"),
            ("ETIMEDOUT", "连接超时（设备未上电或超出范围）"),
            ("EACCES", "权限不足（检查蓝牙服务与 rfkill）"),
            ("EPERM", "权限不足（检查蓝牙服务与 rfkill）"),
            ("ENODEV", "蓝牙适配器不存在")):
        value = getattr(errno, name, None)
        if value is not None:
            table[value] = text
    return table.get(code, str(exc))
