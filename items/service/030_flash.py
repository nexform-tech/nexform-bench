# -*- coding: utf-8 -*-
"""产线操作：固件烧录（pyocd / DAPLink SWD）。

`firmware` 判据为空时本项跳过；填入 `.bin` / `.hex` / `.elf` 路径后执行。
烧录会擦写固件覆盖范围内的 Flash，不可逆；SWD halt 会让电机约 100 ms 内松力，
已使能时默认拒绝，`disable` 会先失能（必须先支撑）。
"""
ITEM = {
    "id": "service.flash",
    "title": "产线：烧录固件",
    "domain": "service",
    "order": 30,
    "description": "pyocd / DAPLink SWD 烧录；firmware 为空时跳过。",
    "timeout_s": 600,
    "manual_judgement": True,
    "criteria": {
        "firmware": "",
        "target": "",
        "probe": "",
        "frequency": "",
        "connect": "",
        "addr": "",
        "pyocd": "",
        "port": "",
        "disable": False,
        "timeout": 20.0,
    },
}


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过烧录")
        return ctx.pass_("fake 烧录")

    firmware = str(ctx.criteria("firmware", "") or "").strip()
    if not firmware:
        ctx.skip("未配置 firmware 判据（固件路径）")

    from _common.service_report import ItemReport
    from nexform_bench.production import flash

    result = flash.run(
        ItemReport(ctx),
        firmware=firmware,
        target=str(ctx.criteria("target", "") or flash.DEFAULT_TARGET),
        probe=str(ctx.criteria("probe", "")),
        frequency=str(ctx.criteria("frequency", "")
                      or flash.DEFAULT_FREQUENCY),
        connect=str(ctx.criteria("connect", "") or flash.DEFAULT_CONNECT),
        addr=str(ctx.criteria("addr", "")
                 or hex(flash.DEFAULT_FLASH_ADDR)),
        pyocd_path=str(ctx.criteria("pyocd", "")),
        port=str(ctx.criteria("port", "")),
        disable=bool(ctx.criteria("disable", False)),
        wait_s=float(ctx.criteria("timeout", 20.0)),
        should_stop=ctx.check_abort,
    )
    if result.get("ok"):
        return ctx.pass_(str(result.get("detail") or "烧录完成"),
                         data=dict(result.get("data") or {}))
    return ctx.fail(str(result.get("detail") or "烧录失败"),
                    data=dict(result.get("data") or {}))


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
