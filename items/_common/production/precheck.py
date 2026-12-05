# -*- coding: utf-8 -*-
"""写 Flash / 进 DFU 前的使能预检。

激活与擦除都要求机械臂未使能。共用同一份判据和文案，避免两条流程各写一套。
"""
from __future__ import annotations

import time


def ensure_disabled(ctx, arm, *, disable: bool) -> bool:
    """确认未使能；已使能时只有 ``disable=True`` 才继续。返回是否可继续。"""
    try:
        state = arm.get_state(refresh=True, timeout=1.0).value
    except Exception as exc:                     # noqa: BLE001
        ctx.warn(f"读取状态帧失败：{exc}（继续，由固件门禁兜底）")
        return True
    if not (state and state.enabled):
        return ctx.step("使能预检", True, "未使能，可继续")
    if not disable:
        ctx.step(
            "使能预检", False,
            "机械臂处于使能状态，拒绝执行。请先支撑住机械臂并手动失能，"
            "或把本项的 disable 判据设为 true（有负载会下垂）")
        return False
    ctx.warn("机械臂已使能，按 disable 判据执行失能；请确认已支撑")
    if not ctx.confirm("确认已支撑、可以失能？", default=False):
        return False
    try:
        arm.disable()
        time.sleep(0.3)
        state = arm.get_state(refresh=True, timeout=1.0).value
    except Exception as exc:                     # noqa: BLE001
        ctx.step("失能", False, str(exc))
        return False
    if state and state.enabled:
        ctx.step("使能预检", False, "disable 后仍报告 enabled，拒绝执行")
        return False
    return ctx.step("失能", True, "已失能")
