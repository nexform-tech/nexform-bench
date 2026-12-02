# -*- coding: utf-8 -*-
"""产线工具共用的 SDK / 串口解析。

复用 ``maintenance.ensure_sdk_paths`` 的 sdk_paths 规则（环境变量优先于
``config/hardware.yaml``），并断言导入的 ``litearm`` 确实来自配置的目录。
"""
from __future__ import annotations

import glob
import os
import sys
from pathlib import Path
from typing import List, Optional

from ..maintenance import configured_port, ensure_sdk_paths

CDC_VID = 0x1D50
CDC_PID = 0x606F


def import_litearm():
    ensure_sdk_paths()
    try:
        import litearm
    except ImportError as exc:
        raise RuntimeError(
            "未安装 litearm-python；装进运行环境或在 "
            "config/hardware.yaml 的 sdk_paths 指向源码") from exc
    return litearm


def resolve_port(litearm, port: str = "") -> str:
    """显式端口 > 配置端口（存在才算）> VID:PID 自动探测。"""
    resolved = (str(port or "").strip()
                or configured_port()
                or (litearm.find_cdc_port() or ""))
    if not resolved:
        raise RuntimeError(
            "未找到 STM32 CDC（1d50:606f）：检查 USB 线/供电，"
            "或在 config/hardware.yaml 的 arm.port 指定串口")
    return resolved


def list_cdc_ports() -> List[str]:
    """枚举 ``1d50:606f`` 的 CDC 口；pyserial 缺失时退回 /dev 通配。"""
    try:
        from serial.tools import list_ports
    except ImportError:
        return sorted(glob.glob("/dev/ttyACM*"))
    return sorted(
        str(info.device) for info in list_ports.comports()
        if info.vid == CDC_VID and info.pid == CDC_PID)


def choose_port(port: str = "") -> str:
    """显式端口 / 唯一 CDC / 报错（多个时要求显式指定）。"""
    if port:
        return str(port)
    ports = list_cdc_ports()
    if not ports:
        raise RuntimeError(
            "未找到 LiteArm CDC (1d50:606f)；请插好 USB 或显式指定端口")
    if len(ports) > 1:
        raise RuntimeError(
            f"发现多个 LiteArm CDC：{', '.join(ports)}；请显式指定端口"
            "（板载 gs_usb CAN 桥也报 1d50:606f）")
    return ports[0]


def sdk_origin(litearm) -> str:
    return str(getattr(litearm, "__file__", "") or "")


def add_sys_path(path: Path) -> None:
    if path.is_dir() and str(path) not in sys.path:
        sys.path.insert(0, str(path))


def find_litearm_root(explicit: str = "") -> Optional[Path]:
    """找含 ``litearm/__init__.py`` 的目录（用于 ``--sdk-src``）。"""
    candidates = []
    if explicit:
        candidates += [Path(explicit).expanduser(),
                       Path(explicit).expanduser() / "src"]
    env = os.environ.get("NEXFORM_BENCH_SDK_PATHS", "")
    for entry in env.split(os.pathsep):
        if entry.strip():
            candidates += [Path(entry).expanduser(),
                           Path(entry).expanduser() / "src"]
    for root in candidates:
        try:
            root = root.resolve()
        except OSError:
            continue
        if (root / "litearm" / "__init__.py").is_file():
            return root
    return None
