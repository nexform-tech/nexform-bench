# -*- coding: utf-8 -*-
"""产线操作：擦除激活（DFU 擦授权扇区 6）。

只擦 `0x080C0000` 的许可证记录，不烧固件、不动参数区。擦除不可逆，设备
回到未激活，需要重新激活。进 DFU 前会做权限预检，避免板子卡在 bootloader。
"""
ITEM = {
    "id": "service.erase_license",
    "title": "产线：擦除激活",
    "domain": "service",
    "order": 20,
    "requires": ["stm32"],
    "description": "DFU 擦除授权扇区 6；不可逆，回读 state==0 验证。",
    "timeout_s": 300,
    "manual_judgement": True,
    "criteria": {
        "port": "",
        "timeout": 60.0,
        # 整臂测试收尾（arm.finalizer）会保持使能；擦除前默认自动失能。
        "disable": True,
        "force": False,
        "repair": True,
    },
}


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过擦除激活")
        return ctx.pass_("fake 擦除激活")

    from _common.service_report import ItemReport
    from _common.production import erase_license

    result = erase_license.run(
        ItemReport(ctx),
        port=str(ctx.criteria("port", "")),
        timeout=float(ctx.criteria("timeout", 60.0)),
        disable=bool(ctx.criteria("disable", True)),
        force=bool(ctx.criteria("force", False)),
        repair=bool(ctx.criteria("repair", True)),
    )
    if result.get("ok"):
        return ctx.pass_(str(result.get("detail") or "擦除完成"),
                         data=dict(result.get("data") or {}))
    return ctx.fail(str(result.get("detail") or "擦除失败"),
                    data=dict(result.get("data") or {}))


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
