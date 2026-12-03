# -*- coding: utf-8 -*-
"""产线操作：控制板激活（0x3F 写授权记录）—— 不需要任何 YAML 配置。

激活服务地址与注册联系人写在本文件顶部（部署时按产线修改），因此单文件版
解包到临时目录也能直接激活，不再依赖 ``config/production.yaml``。

凭据来源：

- 本地文件：`license` 判据指向 `lic.json`（不联网）；
- 云端：留空 `license`，用脚本内置的地址与联系人向激活服务领取。

写入前必须未使能；`disable` 会先失能（有负载会下垂，必须先支撑）。
"""
from __future__ import annotations

from pathlib import Path

ITEM = {
    "id": "service.activate",
    "title": "产线：控制板激活",
    "domain": "service",
    "order": 10,
    "requires": ["stm32"],
    "description": "写 0x3F 激活记录：本地凭据或脚本内置产线信息领取，回读 0x2F 验证。",
    "timeout_s": 300,
    "manual_judgement": True,
    "criteria": {
        "port": "",
        "license": "",
        "url": "",
        "force": False,
        "disable": False,
    },
}

# ── 部署常量（本台架固定产线信息；换产线时改这里，不需要任何配置文件）──────
ACTIVATION_URL = "https://act.nexform.tech"
ACTIVATION_PATH = "/api/v1/license"
CONSENT_TEXT_VERSION = "draft-4"
CONTACT = {
    "name": "shilei",
    "phone": "15257982378",
    "organization": "111111",
    "wechatId": "",
    "email": "3100489818@qq.com",
    "region": "1111",
    "industry": "",
    "purpose": "",
}
DIAGNOSTICS = {
    "studio": "nexform-bench",
    "sdk": "litearm-python",
    "firmware": "",
}


class _Steps:
    """把步骤记录到测试项日志（ctx），格式与产线工具一致。"""

    def __init__(self, ctx):
        self.ctx = ctx
        self.rows = []

    def step(self, name: str, ok: bool, detail: str = "") -> bool:
        ok = bool(ok)
        self.rows.append({"name": str(name), "ok": ok, "detail": str(detail)})
        line = "{}. {}：{}".format(len(self.rows), name,
                                   "通过" if ok else "未通过")
        if detail:
            line += " — " + str(detail)
        (self.ctx.ok if ok else self.ctx.error)(line)
        return ok

    def data(self) -> dict:
        return {"steps": list(self.rows)}


class _Report:
    """``production.precheck`` 需要的 ``info/ok/warn/error/step/confirm`` 适配。"""

    def __init__(self, ctx, steps: _Steps):
        self.ctx = ctx
        self.steps = steps

    def info(self, text: str) -> None:
        self.ctx.info(str(text))

    def ok(self, text: str) -> None:
        self.ctx.ok(str(text))

    def warn(self, text: str) -> None:
        self.ctx.warn(str(text))

    def error(self, text: str) -> None:
        self.ctx.error(str(text))

    def step(self, name: str, ok: bool, detail: str = "") -> bool:
        return self.steps.step(name, ok, detail)

    def confirm(self, prompt: str, default: bool = False) -> bool:
        return self.ctx.confirm(str(prompt), default=bool(default))


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过激活")
        return ctx.pass_("fake 激活")

    from nexform_bench.production import license as lic
    from nexform_bench.production.precheck import ensure_disabled
    from nexform_bench.production.sdk import import_litearm, resolve_port

    steps = _Steps(ctx)
    try:
        litearm = import_litearm()
    except Exception as exc:                     # noqa: BLE001
        steps.step("SDK", False, str(exc))
        return ctx.fail("litearm SDK 不可用", data=steps.data())
    steps.step("SDK", True, "litearm-python")

    try:
        port = resolve_port(litearm, str(ctx.criteria("port", "") or ""))
    except Exception as exc:                     # noqa: BLE001
        steps.step("串口", False, str(exc))
        return ctx.fail("未找到可用串口", data=steps.data())
    steps.step("串口", True, port)

    try:
        arm = litearm.Arm(port=port).connect()
    except Exception as exc:                     # noqa: BLE001
        steps.step("连接", False, "{}：{}".format(port, exc))
        return ctx.fail("连接 STM32 失败", data=steps.data())
    steps.step("连接", True, port)

    try:
        try:
            info = arm.license(timeout=2.0)
        except Exception as exc:                 # noqa: BLE001
            steps.step("读授权", False, str(exc))
            return ctx.fail("读取授权记录（0x2F）失败", data=steps.data())
        uid = str(info.uid_hex)
        steps.step("读授权", True, "UID {}，{}（state={}）".format(
            uid, info.state_name, info.state))

        if info.activated and not bool(ctx.criteria("force", False)):
            ctx.info("设备已激活：cust_id={}，issued={}；确需重写请把 force 判据"
                     "设为 true".format(info.cust_id, info.issued))
            return ctx.pass_("设备已激活，无需重复写入",
                             data={"uid": uid, "state": int(info.state)})

        license_path = str(ctx.criteria("license", "") or "").strip()
        if license_path:
            path = Path(license_path).expanduser()
            if not path.is_file():
                steps.step("读取凭据", False, "文件不存在：{}".format(path))
                return ctx.fail("凭据文件不存在", data=steps.data())
            try:
                credential = lic.parse_license(
                    path.read_text(encoding="utf-8"), expected_uid=uid)
            except (lic.LicenseFileError, OSError) as exc:
                steps.step("读取凭据", False, str(exc))
                return ctx.fail("本地凭据解析失败", data=steps.data())
            steps.step("读取凭据", True, "本地文件 {}".format(path))
            source_desc = "本地凭据 {}".format(path)
        else:
            base_url = (str(ctx.criteria("url", "") or "").strip()
                        or ACTIVATION_URL)
            payload = {
                "uid": uid,
                "contact": CONTACT,
                "consent": {"granted": True},
                "diagnostics": DIAGNOSTICS,
            }
            ctx.info("激活服务 : {}".format(base_url.rstrip("/") + ACTIVATION_PATH))
            ctx.info("将提交脚本内置的产线注册信息（姓名/电话/邮箱等）领取凭据。")
            if not ctx.confirm("向激活服务提交以上信息？", default=False):
                return ctx.fail("操作者取消")
            try:
                request = lic.build_request(payload)
                credential = lic.request_license(base_url, request,
                                                 expected_uid=uid)
            except (lic.ActivationError, lic.LicenseFileError) as exc:
                reason = getattr(exc, "reason", "")
                detail = "{}：{}".format(reason, exc) if reason else str(exc)
                steps.step("领取凭据", False, detail)
                return ctx.fail("领取凭据失败：{}".format(detail),
                                data=steps.data())
            steps.step("领取凭据", True, "cust_id={}，issued={}".format(
                credential["cust_id"], credential["issued"]))
            source_desc = "云端 {}".format(base_url)

        if not ensure_disabled(_Report(ctx, steps), arm,
                               disable=bool(ctx.criteria("disable", False))):
            return ctx.fail("使能预检未通过，拒绝写激活", data=steps.data())

        ctx.info("UID      : {}".format(uid))
        ctx.info("凭据来源 : {}".format(source_desc))
        ctx.info("cust_id  : {}，issued={}，flags={}".format(
            credential["cust_id"], credential["issued"],
            credential.get("flags") or 0))
        ctx.info("影响     : 写板子授权记录（Flash），可用 erase-license 撤销。")
        if not ctx.confirm("确认写入激活？", default=False):
            return ctx.fail("操作者取消")

        try:
            arm.activate(cust_id=int(credential["cust_id"]),
                         issued=int(credential["issued"]),
                         flags=int(credential.get("flags") or 0),
                         mac=credential["mac"])
        except Exception as exc:                 # noqa: BLE001
            steps.step("写激活", False, str(exc))
            return ctx.fail("写入激活（0x3F）失败", data=steps.data())
        steps.step("写激活", True, "cust_id={}，issued={}".format(
            credential["cust_id"], credential["issued"]))

        try:
            after = arm.license(timeout=2.0)
        except Exception as exc:                 # noqa: BLE001
            steps.step("回读", False, "写入后回读失败：{}".format(exc))
            return ctx.fail("写入后回读失败", data=steps.data())
        if not after.activated:
            steps.step("回读", False, "写入后仍为 {}（state={}）".format(
                after.state_name, after.state))
            return ctx.fail("写入后回读仍未激活", data=steps.data())
        steps.step("回读", True, "{}（state={}，cust_id={}）".format(
            after.state_name, after.state, after.cust_id))
        return ctx.pass_("激活成功：cust_id={}，state={}".format(
            after.cust_id, after.state),
            data={"uid": uid, "state": int(after.state),
                  "cust_id": int(after.cust_id), "steps": steps.data()["steps"]})
    finally:
        try:
            arm.close()
        except Exception:                        # noqa: BLE001
            pass


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
