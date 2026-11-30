# -*- coding: utf-8 -*-
"""整臂收尾：回零、声明静态保持，**保持使能**交给下一位操作员。

⛔ 故意不失能：失能后机械臂会在重力下漂出软限位，甚至自由下坠。
   要打包发货需要失能时，另做一个「明确确认 + 失能」的独立项，别塞进这里。
"""

ITEM = {
    "id": "arm.finalizer",
    "title": "整臂收尾：回零保持",
    "domain": "arm",
    "order": 990,
    "requires": ["stm32"],
    "description": "回零 + park 声明；保持使能，不失能。",
    "timeout_s": 180,
}


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过收尾")
        return ctx.pass_("fake 收尾")

    from _common import bench_hw as hw

    with hw.arm_session(ctx, enable=True) as arm:
        ctx.info("收尾：回零")
        arm.home()
        arm.park()
        state = hw.state_of(arm)
        if not state.enabled:
            return ctx.fail("收尾后机械臂不是使能保持状态")
        ctx.info(f"收尾完成：mode={state.mode}（{state.mode_name}），保持使能")
    return ctx.pass_("回零并保持使能")


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
