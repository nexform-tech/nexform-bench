# -*- coding: utf-8 -*-
"""整臂回零：调用 SDK `home()`，检查每轴回到零位的偏差。"""

import math

ITEM = {
    "id": "arm.home",
    "title": "整臂回零",
    "domain": "arm",
    "order": 20,
    "requires": ["stm32"],
    "description": "SDK home()，按每轴 |q| 判断回零是否到位。",
    "timeout_s": 180,
    "criteria": {
        "warn_deg": 0.5,        # 只告警
        "fail_deg": 2.0,        # 不通过
    },
}


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过回零")
        return ctx.pass_("fake 回零")

    from _common import bench_hw as hw

    if not ctx.confirm("回零会让机械臂展开到零位，确认活动范围内无人？", default=True):
        return ctx.fail("操作员取消回零")

    with hw.arm_session(ctx, enable=True) as arm:
        ctx.info("开始回零")
        arm.home()
        ctx.sleep(0.3)
        # home() 返回到位帧；再读一帧确认稳定。
        q = hw.q_of(arm)
        degrees = [abs(v) * 180.0 / math.pi for v in q]
        worst = max(degrees)
        ctx.info("每轴 |q|(°)：" + "  ".join(f"{v:.3f}" for v in degrees))
        fail = float(ctx.criteria("fail_deg", 2.0))
        warn = float(ctx.criteria("warn_deg", 0.5))
        ctx.log(f"判据 最大|q| {worst:.3f}° ≤ {fail:g}° → "
                f"{'PASS' if worst < fail else 'FAIL'}",
                "info" if worst < fail else "warn")
        ctx.log(f"告警线 {warn:g}° → "
                f"{'未触发' if worst < warn else '触发（不判失败）'}", "info")
        if worst >= fail:
            return ctx.fail(f"最大回零偏差 {worst:.3f}° 超过上限")
        if worst >= float(ctx.criteria("warn_deg", 0.5)):
            ctx.warn(f"最大回零偏差 {worst:.3f}° 偏大（未判失败）")
        return ctx.pass_(f"最大回零偏差 {worst:.3f}°", data={"max_deg": worst})


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
