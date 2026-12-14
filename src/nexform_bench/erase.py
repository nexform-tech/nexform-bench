# -*- coding: utf-8 -*-
"""擦除授权扇区 6（DFU）—— 自包含实现，运行收尾钩子与手动 CLI 共用。

流程与旧产线上位机一致：

    连接 STM32 → 读 0x2F → 确认未使能 → DFU 权限预检 → 0x15 进 DFU
    → 等 0483:df11 → 擦扇区 6 (0x080C0000) → leave(reset)
    → 轮询重连回读 0x2F（判据 state == 0）

DFU 引擎从 `litearm-production-host` 的 `litearm_hw/hw/dfu/engine.py` 逐字
搬运（`dfu_engine.py`），只依赖 pyusb + libusb。这里不再需要外部仓库、系统
Python 或产线上位机的 fullarm 模块。

⚠ 权限：Linux 下非 root 需要一条 `0483:df11` 的 udev 规则。预检不做自动提权
（GUI 里弹 sudo 会把界面卡住），缺失时直接给出可复制执行的修复命令。
"""
from __future__ import annotations

import grp
import os
import re
import sys
import time
from pathlib import Path
from typing import Callable, Dict, Optional

from . import dfu_engine
from .activation import (
    ActivationError, _import_litearm, _noop_log, _resolve_port,
)

DeviceLog = Callable[[str, str], None]

DFU_ACCESS_ENV = "NEXFORM_BENCH_DFU_ACCESS"
LICENSE_SECTOR_START = dfu_engine.LICENSE_SECTOR_START

UDEV_RULE_DIRS = (
    "/etc/udev/rules.d",
    "/run/udev/rules.d",
    "/usr/lib/udev/rules.d",
    "/lib/udev/rules.d",
)
_DFU_RULE_TEXT = ('SUBSYSTEM=="usb", ATTR{idVendor}=="0483", '
                  'ATTR{idProduct}=="df11", MODE="0666"')
DFU_FIX = (
    "修复（只需一次）：\n"
    f"  echo '{_DFU_RULE_TEXT}' | sudo tee /etc/udev/rules.d/99-litearm-dfu.rules\n"
    "  sudo udevadm control --reload-rules && sudo udevadm trigger\n"
    "  然后给板子断电重上电（让规则作用到新插入的设备）。"
)


def _logical_rules(text: str):
    buf = ""
    for raw in text.splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if s.endswith("\\"):
            buf += s[:-1] + " "
            continue
        yield buf + s
        buf = ""
    if buf:
        yield buf


def _rule_grants_access(line: str) -> bool:
    low = line.lower()
    if "uaccess" in low:
        return True
    match = re.search(r'mode\s*[:+]?=\s*"?([0-7]{3,4})', low)
    if not match:
        return False
    mode = int(match.group(1), 8)
    if mode & 0o002:
        return True
    group = re.search(r'group\s*[:+]?=\s*"([^"]+)"', line, re.I)
    if group and (mode & 0o020):
        try:
            gid = grp.getgrnam(group.group(1)).gr_gid
        except KeyError:
            return False
        return gid in os.getgroups()
    return False


def preflight_dfu_access() -> str:
    """进入 DFU **之前**确认当前用户能打开 0483:df11。空串 = 可以。"""
    if os.environ.get(DFU_ACCESS_ENV, "").strip().lower() in (
            "1", "true", "yes", "on"):
        return ""
    if not sys.platform.startswith("linux") or os.geteuid() == 0:
        return ""
    if not dfu_engine.available():
        return (f"DFU 后端不可用（{dfu_engine.backend_status()}）—— "
                "无法在擦除后把板子拉出 bootloader，因此不进入 DFU。")

    matched = []
    for directory in UDEV_RULE_DIRS:
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        for name in names:
            if not name.endswith(".rules"):
                continue
            try:
                text = Path(directory, name).read_text(encoding="utf-8",
                                                       errors="ignore")
            except OSError:
                continue
            for line in _logical_rules(text):
                low = line.lower()
                if "0483" in low and "df11" in low:
                    matched.append(line)
    if any(_rule_grants_access(line) for line in matched):
        return ""
    return ("缺少 0483:df11 的 udev 权限：板子进 DFU 后当前用户打不开它，"
            "会一直停在 bootloader。\n" + DFU_FIX)


def _wait_dfu(timeout_s: float, log: DeviceLog):
    """等 DFU 设备并打开；成功返回会话，失败抛 RuntimeError。"""
    deadline = time.monotonic() + max(0.0, timeout_s)
    denied = False
    while time.monotonic() < deadline:
        dev = dfu_engine.find_device()
        if dev is not None:
            try:
                return dfu_engine.DfuDevice(dev).open()
            except Exception as exc:             # noqa: BLE001
                text = str(exc).lower()
                if "access" in text or "permission" in text or "errno 13" in text:
                    denied = True
                else:
                    raise
        time.sleep(0.2)
    if denied:
        raise RuntimeError(
            "DFU 设备存在但当前用户打不开（Access denied）。\n"
            "⚠ 板子现在停在 ROM bootloader，应用没有运行，机械臂不会上电。\n"
            "恢复：拔掉 STM32 的 USB 与电源，静置 2 s 后重新上电（不要按住 BOOT）。\n"
            + DFU_FIX)
    raise RuntimeError(
        f"{timeout_s:.0f}s 内没等到 DFU 设备（0483:df11）—— 检查 USB 线；"
        "进 DFU 失败时按住 BOOT 再上电。")


def _reconnect_license(litearm, *, timeout_s: float, log: DeviceLog):
    """等设备从 DFU 回来，返回 (port, LicenseInfo)；超时返回 (port, None)。"""
    deadline = time.monotonic() + max(0.0, timeout_s)
    port = ""
    while time.monotonic() < deadline:
        port = litearm.find_cdc_port() or ""
        if port:
            try:
                arm = litearm.Arm(port=port).connect()
            except Exception:                    # noqa: BLE001
                time.sleep(0.3)
                continue
            try:
                return port, arm.license(timeout=2.0)
            except Exception:                    # noqa: BLE001
                pass
            finally:
                try:
                    arm.close()
                except Exception:                # noqa: BLE001
                    pass
        time.sleep(0.3)
    return port, None


def run_erase(*, port: str = "", dfu_timeout_s: float = 60.0,
              disable_if_enabled: bool = True,
              sdk_paths: Optional[list] = None,
              log: Optional[DeviceLog] = None) -> Dict[str, object]:
    """擦除授权扇区 6 并回读确认 `state == 0`。失败也返回结果，不抛给钩子。"""
    emit = log or _noop_log

    def fail(reason: str, detail: str) -> Dict[str, object]:
        emit("error", detail)
        return {"ok": False, "reason": reason, "detail": detail}

    try:
        litearm = _import_litearm(list(sdk_paths or []))
    except Exception as exc:                     # noqa: BLE001
        return fail("sdk", f"加载 litearm 失败：{exc.__class__.__name__}: {exc}")
    try:
        resolved = _resolve_port(litearm, port)
    except ActivationError as exc:
        return fail("port", str(exc))

    emit("info", f"串口：{resolved}")
    try:
        arm = litearm.Arm(port=resolved).connect()
    except Exception as exc:                     # noqa: BLE001
        return fail("connect", f"连接 {resolved} 失败：{exc}")

    try:
        try:
            info = arm.license(timeout=2.0)
        except Exception as exc:                 # noqa: BLE001
            return fail("license_read", f"读取授权记录（0x2F）失败：{exc}")
        emit("info", f"当前激活记录：UID {info.uid_hex}，{info.state_name}"
                     f"（cust_id={info.cust_id}，issued={info.issued}）")

        state = None
        try:
            state = arm.get_state(refresh=True, timeout=1.0).value
        except Exception as exc:                 # noqa: BLE001
            emit("warn", f"读取状态帧失败：{exc}（继续，固件门禁兜底）")
        if state is not None and getattr(state, "enabled", False):
            if not disable_if_enabled:
                return fail("enabled", "机械臂处于使能状态，拒绝进 DFU。"
                                       "请先支撑住机械臂并手动失能。")
            emit("warn", "机械臂已使能，按配置先失能；请确认已支撑（可能下垂）。")
            try:
                arm.disable()
                time.sleep(0.3)
                state = arm.get_state(refresh=True, timeout=1.0).value
            except Exception as exc:             # noqa: BLE001
                return fail("disable", f"失能失败：{exc}")
            if state is not None and getattr(state, "enabled", False):
                return fail("disable", "disable 后仍报告 enabled，拒绝进 DFU")

        blocker = preflight_dfu_access()
        if blocker:
            return fail("dfu_access", blocker)

        emit("info", "进入 DFU（0x15）")
        try:
            arm.enter_dfu()
        except Exception as exc:                 # noqa: BLE001
            return fail("enter_dfu", f"进入 DFU 失败：{exc}")
    finally:
        try:
            arm.close()
        except Exception:                        # noqa: BLE001
            pass

    try:
        session = _wait_dfu(float(dfu_timeout_s), emit)
    except Exception as exc:                     # noqa: BLE001
        return fail("dfu_wait", str(exc))

    emit("info", f"擦除授权扇区 6 (0x{LICENSE_SECTOR_START:08X})")
    try:
        session.erase_sector_verified(
            LICENSE_SECTOR_START, note=lambda text: emit("info", text))
    except Exception as exc:                     # noqa: BLE001
        return fail("erase", f"擦除扇区失败：{exc}")
    finally:
        try:
            session.leave(reset=True)
        except Exception as exc:                 # noqa: BLE001
            emit("warn", f"退出 DFU 失败（请断电重上电）：{exc}")

    emit("info", "等待设备重枚举并回读授权记录")
    again_port, again = _reconnect_license(
        litearm, timeout_s=float(dfu_timeout_s), log=emit)
    if again is None:
        return fail("verify", f"擦除后 {float(dfu_timeout_s):.0f}s 内没能重连回读"
                              " —— 请检查板子是否已退出 DFU")
    if again.activated:
        return fail("verify", f"擦除后仍为 {again.state_name}"
                              f"（state={again.state}，cust_id={again.cust_id}）")
    emit("ok", f"擦除成功：state={again.state}，设备回到未激活")
    return {"ok": True, "detail": "擦除完成", "port": again_port,
            "uid": again.uid_hex, "state": int(again.state)}
