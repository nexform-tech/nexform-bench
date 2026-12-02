# -*- coding: utf-8 -*-
"""擦除激活：只擦授权扇区 6（``0x080C0000``），不烧固件。

    连接 STM32 → 读授权记录 0x2F → 确认未使能 → DFU 权限预检
    → Arm.enter_dfu(0x15) → 等 0483:df11 → 擦除扇区 6
    → leave(reset) → 轮询重连回读 0x2F（判据 state == 0 且 UID 是同一块板）

安全：擦除授权扇区**不可逆**，但只影响许可证，不烧应用固件、不动参数区。
擦除后设备回到未激活，需要重新 ``activate`` 恢复授权。
DFU 权限预检失败时**绝不进入 DFU**，否则板子会卡在 bootloader。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Callable, Optional, Tuple

from . import dfu
from .report import Context
from .sdk import choose_port, import_litearm, resolve_port


def _precheck_enabled(ctx: Context, arm, disable: bool) -> bool:
    try:
        state = arm.get_state(refresh=True, timeout=1.0).value
    except Exception as exc:                     # noqa: BLE001
        ctx.warn(f"读取状态帧失败：{exc}（继续，进 DFU 由固件门禁兜底）")
        return True
    if not (state and state.enabled):
        return ctx.step("使能预检", True, "未使能，可进 DFU")
    if not disable:
        ctx.step(
            "使能预检", False,
            "机械臂处于使能状态，拒绝进 DFU。请先支撑住机械臂并手动失能，"
            "或加 --disable（有负载会下垂）")
        return False
    ctx.warn("机械臂已使能，按 --disable 执行失能；请确认已支撑")
    if not ctx.confirm("确认已支撑、可以失能？", default=False):
        return False
    try:
        arm.disable()
        state = arm.get_state(refresh=True, timeout=1.0).value
    except Exception as exc:                     # noqa: BLE001
        ctx.step("失能", False, str(exc))
        return False
    if state and state.enabled:
        ctx.step("使能预检", False, "disable 后仍报告 enabled，拒绝进 DFU")
        return False
    return ctx.step("失能", True, "已失能")


def _read_with_retry(litearm, port: str, *, timeout_s: float,
                     log: Callable[[str], None]) -> Tuple[object, Optional[str]]:
    """擦除后必须轮询重连：CDC 要等应用重启、USB 重新枚举后才出现。"""
    deadline = time.monotonic() + max(1.0, float(timeout_s))
    last_error = None
    while True:
        try:
            # 重新枚举后 ttyACM 编号可能变；原端口不在就重新按 VID:PID 找。
            resolved = (port if port and Path(port).exists()
                        else (litearm.find_cdc_port() or ""))
            if not resolved:
                raise RuntimeError("未找到 STM32 CDC（应用可能还在重启）")
            arm = litearm.Arm(port=resolved).connect()
            try:
                return arm.license(timeout=2.0), None
            finally:
                try:
                    arm.close()
                except Exception:            # noqa: BLE001
                    pass
        except Exception as exc:             # noqa: BLE001
            last_error = exc
            if time.monotonic() >= deadline:
                return None, last_error
            log(f"重连中…（{exc.__class__.__name__}: {exc}）")
            time.sleep(0.5)


def run(ctx: Context, *, port: str = "", timeout: float = 60.0,
        disable: bool = False, force: bool = False,
        repair: bool = True) -> dict:
    """执行擦除激活；返回 ``{ok, detail, data}``。"""
    litearm = import_litearm()
    resolved = resolve_port(litearm, port or choose_port(""))
    ctx.step("串口", True, resolved)

    arm = litearm.Arm(port=resolved).connect()
    close_arm = True
    try:
        try:
            info = arm.license(timeout=2.0)
        except Exception as exc:                 # noqa: BLE001
            ctx.step("读授权", False, str(exc))
            return {"ok": False, "detail": "读取授权记录（0x2F）失败", "data": {}}
        uid = str(info.uid_hex)
        ctx.step("读授权", True, f"UID {uid}，{info.state_name}（state={info.state}）")

        if not info.activated and not force:
            ctx.info("设备当前未激活，无需擦除；确需强制执行请加 --force")
            return {"ok": True, "detail": "设备当前未激活，无需擦除",
                    "data": {"uid": uid, "state": int(info.state)}}
        if info.activated:
            ctx.info(f"当前激活记录：cust_id={info.cust_id}，issued={info.issued}，"
                     f"flags={info.flags}")

        if not _precheck_enabled(ctx, arm, disable):
            return {"ok": False, "detail": "使能预检未通过，拒绝进 DFU", "data": {}}

        blocker = dfu.preflight_dfu_access()
        if blocker:
            if not repair:
                ctx.step("DFU 权限", False, blocker)
                return {"ok": False, "detail": f"DFU 权限不足：{blocker}", "data": {}}
            ctx.warn("DFU 权限不足，尝试自动提权安装 udev 规则…")
            blocker = dfu.ensure_dfu_access()
            if blocker:
                ctx.step("DFU 权限", False, blocker)
                return {"ok": False, "detail": f"DFU 权限不足：{blocker}", "data": {}}
        ctx.step("DFU 权限", True, "可打开 0483:df11")

        ctx.info(f"UID      : {uid}")
        ctx.info(f"当前状态 : {info.state_name}（state={info.state}）")
        ctx.info("目标     : 擦除授权扇区 6（0x080C0000）")
        ctx.info("影响     : 只擦许可证记录，不烧应用固件、不动参数区；"
                 "擦除后设备回到未激活，需要重新 activate 恢复授权。")
        if not ctx.confirm("确认擦除激活？", default=False):
            return {"ok": False, "detail": "操作者取消", "data": {}}

        try:
            ctx.info("发送 enter_dfu (0x15)…")
            arm.enter_dfu()
        except KeyboardInterrupt:
            ctx.step("enter_dfu", False,
                     "用户中断；设备可能停在 DFU，需重新烧录或重新上电")
            return {"ok": False, "detail": "用户中断（设备可能停在 DFU）", "data": {}}
        except Exception as exc:                 # noqa: BLE001
            ctx.step("enter_dfu", False, str(exc))
            return {"ok": False, "detail": "进入 DFU 失败", "data": {}}
        finally:
            close_arm = False
            try:
                arm.close()
            except Exception:                    # noqa: BLE001
                pass
        ctx.step("enter_dfu", True, "设备已交棒 ROM bootloader")

        try:
            message = dfu.erase_license_sector(
                progress=ctx.info, appear_timeout_s=timeout)
        except KeyboardInterrupt:
            ctx.step("擦除", False,
                     "用户中断；设备可能处于 DFU，请重新执行或断电重上电")
            return {"ok": False, "detail": "用户中断（设备可能处于 DFU）", "data": {}}
        except Exception as exc:                 # noqa: BLE001
            ctx.step("擦除", False, str(exc))
            return {"ok": False, "detail": "擦除授权扇区失败", "data": {}}
        ctx.step("擦除", True, message)

        ctx.info("等待设备重枚举并回读授权记录…")
        after, last_error = _read_with_retry(
            litearm, resolved, timeout_s=timeout, log=ctx.info)
        if after is None:
            ctx.step("回读", False, f"重连读取失败：{last_error}")
            return {"ok": False, "detail": "擦除后重连回读失败", "data": {}}
        if str(after.uid_hex) != uid:
            ctx.step("回读", False,
                     f"重连到另一块板（回读 UID {after.uid_hex}，原 UID {uid}）；"
                     "无法确认原板状态，请手工确认")
            return {"ok": False, "detail": "重连到另一块板", "data": {}}
        if int(after.state) != 0:
            ctx.step("回读", False,
                     f"擦除后仍为 {after.state_name}（state={after.state}）")
            return {"ok": False, "detail": "擦除后回读仍为已激活", "data": {}}
        ctx.step("回读", True, f"UID {after.uid_hex}，{after.state_name}"
                               "（state=0）")
        return {"ok": True, "detail": f"擦除激活成功：UID {after.uid_hex}，state=0",
                "data": {"uid": uid, "state": 0}}
    finally:
        if close_arm:
            try:
                arm.close()
            except Exception:                    # noqa: BLE001
                pass
