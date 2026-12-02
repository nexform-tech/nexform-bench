# -*- coding: utf-8 -*-
"""单电机 CAN 在线：拉起 SocketCAN、注册电机（读寄存器确认 MST_ID）、收状态帧。"""

ITEM = {
    "id": "motor.can",
    "title": "电机 CAN 在线",
    "domain": "motor",
    "order": 10,
    "requires": ["can"],
    "description": "CAN 口就绪 + 电机应答（读寄存器 + 状态帧）。只读，不使能。",
    "timeout_s": 30,
}


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过 CAN 检查")
        return ctx.pass_("fake CAN")

    from _common import bench_hw as hw

    with hw.motor_bus(ctx) as (controller, motor):
        ctx.info(f"电机已注册：can_id=0x{motor.can_id:02X} "
                 f"mst_id=0x{motor.mst_id:02X} type={motor.motor_type.name}")
        got = False
        for _ in range(20):
            if controller.poll(0.1) is not None:
                got = True
                break
        if not got:
            return ctx.fail("1 秒内没有收到状态帧")
        ctx.info(f"状态帧：pos={motor.position:.3f} rad，"
                 f"err={motor.error}，温度 {motor.t_mos}/{motor.t_coil}°C")
        if int(motor.error) not in (0, 1):
            return ctx.fail(f"电机上报故障码 {motor.error}")
    return ctx.pass_("CAN 与电机在线")


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
