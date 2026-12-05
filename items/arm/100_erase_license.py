# -*- coding: utf-8 -*-
"""整臂收尾后：擦除激活（DFU 擦授权扇区 6）。

本项排在 `arm.finalizer`（order 990）之后，作为出厂流程的最后一步：把
``0x080C0000`` 的许可证记录擦掉，设备回到未激活。

⚠ 擦除不可逆，但只影响许可证，不烧应用固件、不动参数区。
   擦除后设备需要重新 ``activate`` 才能恢复授权。

安全：

- `arm.finalizer` 会**保持使能**；本项先要求操作员确认已支撑，再失能、
  校验确实失能后才进 DFU（沿用旧产线 ``disable`` 判据，默认 true）。
- 进 DFU 前做权限预检；打不开 ``0483:df11`` 时**绝不进入 DFU**，否则板子
  会卡在 ROM bootloader。
- 擦除后轮询重连并回读 0x2F：要求 ``state == 0`` 且 UID 是同一块板。
"""

ITEM = {
    "id": "arm.erase_license",
    "title": "整臂收尾后：擦除激活（DFU）",
    "domain": "arm",
    "order": 1000,
    "requires": ["stm32"],
    "description": "DFU 擦除授权扇区 6；不可逆，回读 state==0 验证。",
    "timeout_s": 300,
    "manual_judgement": True,
    "criteria": {
        "port": "",
        "timeout": 60.0,
        # arm.finalizer 保持使能；擦除前默认自动失能（先确认已支撑）。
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
