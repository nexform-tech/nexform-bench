# -*- coding: utf-8 -*-
"""示例收尾项：必须最后执行，负责把设备交回安全状态。

接真实硬件后，这里做：回定义位姿 → 失能 → （可选）进 DFU / 擦授权扇区。
框架不会替你动作，但会保证它排在你勾选的最后一项。
"""

ITEM = {
    "id": "demo.finalizer",
    "title": "收尾：安全回位（占位）",
    "domain": "demo",
    "order": 990,
    "description": "占位收尾项。接硬件后在这里回位姿并失能。",
    "timeout_s": 120,
}


def run(ctx):
    ctx.info("收尾：占位实现，接硬件后在这里回位姿并失能")
    return ctx.pass_("收尾完成")


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
