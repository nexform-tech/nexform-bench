# -*- coding: utf-8 -*-
"""LiteArm 控制板激活（``CMD_ACTIVATE 0x3F``）。

流程：

    连接 STM32 → 读授权记录 0x2F（UID/激活状态）→ 未激活则领凭据
    → 确认未使能 → Arm.activate(0x3F) → 回读 0x2F 验证

凭据来源二选一：

- **云端**（默认）：按 UID 向 ``config/production.yaml`` 里的激活服务领一份
  厂商预置凭据；请求会提交配置里的联系人信息。
- **本地文件**（``--license lic.json``）：不联网。

安全：写激活是写板子 Flash；可用 ``erase-license`` 撤销。写入前必须未使能；
``--disable`` 会先失能（有负载会下垂，必须先支撑）。
"""
from __future__ import annotations

import time
from pathlib import Path

from . import license as lic
from .config import ProductionConfig, load_production_config
from .report import Context
from .sdk import choose_port, import_litearm, resolve_port


def _precheck_enabled(ctx: Context, arm, disable: bool) -> bool:
    """确认未使能；已使能时只有 ``--disable`` 才继续。"""
    try:
        state = arm.get_state(refresh=True, timeout=1.0).value
    except Exception as exc:                     # noqa: BLE001
        ctx.warn(f"读取状态帧失败：{exc}（继续，写激活由固件门禁兜底）")
        return True
    if not (state and state.enabled):
        return ctx.step("使能预检", True, "未使能，可写激活")
    if not disable:
        ctx.step(
            "使能预检", False,
            "机械臂处于使能状态，拒绝写激活。请先支撑住机械臂并手动失能，"
            "或加 --disable（有负载会下垂）")
        return False
    ctx.warn("机械臂已使能，按 --disable 执行失能；请确认已支撑")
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
        ctx.step("使能预检", False, "disable 后仍报告 enabled，拒绝写激活")
        return False
    return ctx.step("失能", True, "已失能")


def run(ctx: Context, *, port: str = "", license_path: str = "",
        config_path: str = "", url: str = "", disable: bool = False,
        force: bool = False) -> dict:
    """执行激活；返回 ``{ok, detail, data}``。"""
    litearm = import_litearm()
    resolved = resolve_port(litearm, port or choose_port(""))
    ctx.step("连接", True, f"{resolved}")

    arm = litearm.Arm(port=resolved).connect()
    try:
        try:
            info = arm.license(timeout=2.0)
        except Exception as exc:                 # noqa: BLE001
            ctx.step("读授权", False, str(exc))
            return {"ok": False, "detail": "读取授权记录（0x2F）失败", "data": {}}
        uid = str(info.uid_hex)
        ctx.step("读授权", True, f"UID {uid}，{info.state_name}（state={info.state}）")

        if info.activated and not force:
            ctx.info(f"设备已激活：cust_id={info.cust_id}，issued={info.issued}，"
                     f"flags={info.flags}；确需重写请加 --force")
            return {"ok": True, "detail": "设备已激活，无需重复写入",
                    "data": {"uid": uid, "state": int(info.state)}}

        # 凭据来源
        source_desc = ""
        path = Path(license_path).expanduser() if license_path else None
        if path is not None:
            if not path.is_file():
                ctx.step("读取凭据", False, f"文件不存在：{path}")
                return {"ok": False, "detail": f"凭据文件不存在：{path}", "data": {}}
            try:
                credential = lic.parse_license(
                    path.read_text(encoding="utf-8"), expected_uid=uid)
            except (lic.LicenseFileError, OSError) as exc:
                ctx.step("读取凭据", False, str(exc))
                return {"ok": False, "detail": "本地凭据解析失败", "data": {}}
            ctx.step("读取凭据", True, f"本地文件 {path}")
            source_desc = f"本地凭据 {path}"
        else:
            try:
                config: ProductionConfig = load_production_config(
                    Path(config_path).expanduser() if config_path else None)
            except Exception as exc:             # noqa: BLE001
                ctx.step("配置", False, str(exc))
                return {"ok": False, "detail": "产线配置不可用", "data": {}}
            if not config.contact:
                ctx.step("配置", False,
                         "未配置 activation.contact（云端领取凭据需要联系人信息）")
                return {"ok": False, "detail": "缺少激活联系人信息", "data": {}}
            base_url = url.strip() or config.activation_url
            payload = {
                "uid": uid,
                "contact": config.contact,
                "consent": {"granted": True,
                            "text_version": config.consent_text_version},
                "diagnostics": config.diagnostics,
            }
            ctx.info(f"激活服务 : {base_url}")
            ctx.info("将提交 production.yaml 中的联系人信息（姓名/电话/邮箱等）领取凭据。")
            if not ctx.confirm("向激活服务提交以上信息？", default=False):
                return {"ok": False, "detail": "操作者取消", "data": {}}
            try:
                request = lic.build_request(payload)
                credential = lic.request_license(
                    base_url, request, expected_uid=uid)
            except (lic.ActivationError, lic.LicenseFileError) as exc:
                reason = getattr(exc, "reason", "")
                detail = f"{reason + '：' if reason else ''}{exc}"
                ctx.step("领取凭据", False, detail)
                return {"ok": False, "detail": f"领取凭据失败：{detail}", "data": {}}
            ctx.step("领取凭据", True,
                     f"cust_id={credential['cust_id']}，issued={credential['issued']}")
            source_desc = f"云端 {base_url}"

        if not _precheck_enabled(ctx, arm, disable):
            return {"ok": False, "detail": "使能预检未通过，拒绝写激活", "data": {}}

        ctx.info(f"UID      : {uid}")
        ctx.info(f"凭据来源 : {source_desc}")
        ctx.info(f"cust_id  : {credential['cust_id']}，issued={credential['issued']}，"
                 f"flags={credential['flags']}")
        ctx.info("影响     : 写板子授权记录（Flash），可用 erase-license 撤销。")
        if not ctx.confirm("确认写入激活？", default=False):
            return {"ok": False, "detail": "操作者取消", "data": {}}

        try:
            arm.activate(cust_id=int(credential["cust_id"]),
                         issued=int(credential["issued"]),
                         flags=int(credential.get("flags") or 0),
                         mac=credential["mac"])
        except Exception as exc:                 # noqa: BLE001
            ctx.step("写激活", False, str(exc))
            return {"ok": False, "detail": "写入激活（0x3F）失败", "data": {}}
        ctx.step("写激活", True,
                 f"cust_id={credential['cust_id']}，issued={credential['issued']}")

        try:
            after = arm.license(timeout=2.0)
        except Exception as exc:                 # noqa: BLE001
            ctx.step("回读", False, f"写入后回读失败：{exc}")
            return {"ok": False, "detail": "写入后回读失败", "data": {}}
        if not after.activated:
            ctx.step("回读", False,
                     f"写入后仍为 {after.state_name}（state={after.state}）")
            return {"ok": False, "detail": "写入后回读仍未激活", "data": {}}
        ctx.step("回读", True, f"{after.state_name}（state={after.state}，"
                               f"cust_id={after.cust_id}）")
        return {"ok": True,
                "detail": f"激活成功：cust_id={after.cust_id}，state={after.state}",
                "data": {"uid": uid, "state": int(after.state),
                         "cust_id": int(after.cust_id)}}
    finally:
        try:
            arm.close()
        except Exception:                        # noqa: BLE001
            pass
