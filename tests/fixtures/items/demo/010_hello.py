# -*- coding: utf-8 -*-
"""示例测试项：日志、进度、结果。

复制这个文件就能新增一项；框架只读 ITEM 与 run(ctx)。
"""

ITEM = {
    "id": "demo.hello",
    "title": "自检：日志与结果",
    "domain": "demo",
    "order": 10,
    "requires": [],
    "description": "只验证执行框架：日志、进度、结果回传。",
    "timeout_s": 30,
}


def run(ctx):
    ctx.info("开始自检")
    ctx.progress(0.3, "第一步")
    ctx.sleep(0.2)
    ctx.progress(0.7, "第二步")
    ctx.sleep(0.2)
    ctx.ok("自检完成")
    return ctx.pass_("框架链路正常", data={"value": 42})


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
