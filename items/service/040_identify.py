# -*- coding: utf-8 -*-
"""产线操作：机械臂参数辨识（litearm-cpp ``10_identify``）。

需要已构建的 `10_identify` 与 `litearm-cpp`；`bin_dir` / `repo` 为空时自动
搜索，也可用环境变量或 `config/production.yaml` 的 `identify` 段指定。
辨识期间机械臂按傅里叶轨迹运动，reset 可能短暂失去保持力矩。
"""
ITEM = {
    "id": "service.identify",
    "title": "产线：参数辨识",
    "domain": "service",
    "order": 40,
    "description": "litearm-cpp 傅里叶激励辨识，导出 SN_*.yaml。",
    "timeout_s": 3600,
    "manual_judgement": True,
    "criteria": {
        "port": "",
        "cycles": 3,
        "output": "",
        "sn_template": "",
        "coeffs": "",
        "home_first": False,
        "bin_dir": "",
        "repo": "",
        "keep_temp": False,
    },
}


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过参数辨识")
        return ctx.pass_("fake 参数辨识")

    from _common.service_report import ItemReport
    from nexform_bench.production import identify

    output = str(ctx.criteria("output", "") or "")
    if not output and ctx.run_dir is not None:
        output = str(ctx.run_dir / "identify")

    result = identify.run(
        ItemReport(ctx),
        port=str(ctx.criteria("port", "")),
        cycles=int(ctx.criteria("cycles", 3)),
        output=output,
        sn_template=str(ctx.criteria("sn_template", "")),
        coeffs=str(ctx.criteria("coeffs", "")),
        home_first=bool(ctx.criteria("home_first", False)),
        bin_dir=str(ctx.criteria("bin_dir", "")),
        repo=str(ctx.criteria("repo", "")),
        keep_temp=bool(ctx.criteria("keep_temp", False)),
        should_stop=ctx.check_abort,
    )
    if result.get("ok"):
        return ctx.pass_(str(result.get("detail") or "辨识完成"),
                         data=dict(result.get("data") or {}))
    return ctx.fail(str(result.get("detail") or "辨识失败"),
                    data=dict(result.get("data") or {}))


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
