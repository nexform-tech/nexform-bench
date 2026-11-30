# -*- coding: utf-8 -*-
"""示例测试项：人工确认。

`ctx.ask` / `ctx.confirm` / `ctx.choose` 由界面弹窗回答；测试项进程只等结果。
"""

ITEM = {
    "id": "demo.operator_check",
    "title": "自检：人工确认",
    "domain": "demo",
    "order": 20,
    "description": "弹出确认框，演示人工判定与结果回传。",
    "timeout_s": 300,
    "manual_judgement": True,
}


def run(ctx):
    ctx.info("等待操作员确认")
    ok = ctx.confirm("设备外观是否完好？（是 = 通过）", default=True)
    if not ok:
        return ctx.fail("操作员判定外观不合格")
    note = ctx.choose("选择一个演示结论", ["正常", "轻微划痕"], default="正常")
    return ctx.pass_(f"人工判定：{note}", data={"note": note})


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
