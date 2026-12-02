# -*- coding: utf-8 -*-
"""产线操作：控制板激活（0x3F 写授权记录）。

凭据来源：

- 本地文件：`license` 判据指向 `lic.json`（不联网）；
- 云端：留空 `license`，使用 `config/production.yaml` 的激活服务与联系人。

写入前必须未使能；`disable` 会先失能（有负载会下垂，必须先支撑）。
"""
ITEM = {
    "id": "service.activate",
    "title": "产线：控制板激活",
    "domain": "service",
    "order": 10,
    "requires": ["stm32"],
    "description": "写 0x3F 激活记录：本地凭据或云端领取，回读 0x2F 验证。",
    "timeout_s": 300,
    "manual_judgement": True,
    "criteria": {
        "port": "",
        "license": "",
        "config": "",
        "url": "",
        "force": False,
        "disable": False,
    },
}


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过激活")
        return ctx.pass_("fake 激活")

    from _common.service_report import ItemReport
    from nexform_bench.production import activate

    result = activate.run(
        ItemReport(ctx),
        port=str(ctx.criteria("port", "")),
        license_path=str(ctx.criteria("license", "")),
        config_path=str(ctx.criteria("config", "")),
        url=str(ctx.criteria("url", "")),
        disable=bool(ctx.criteria("disable", False)),
        force=bool(ctx.criteria("force", False)),
    )
    if result.get("ok"):
        return ctx.pass_(str(result.get("detail") or "激活完成"),
                         data=dict(result.get("data") or {}))
    return ctx.fail(str(result.get("detail") or "激活失败"),
                    data=dict(result.get("data") or {}))


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
