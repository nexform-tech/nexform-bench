# -*- coding: utf-8 -*-
"""单电机快筛：状态帧健康 → 使能 → 小幅 MIT 动作 → 失能。

台架上的电机可能带负载：失能前确认动作幅度小、且操作员知道会卸力。
"""

ITEM = {
    "id": "motor.check",
    "title": "电机快筛",
    "domain": "motor",
    "order": 20,
    "requires": ["can"],
    "description": "使能后小幅 MIT 动作，检查位置跟随与温度。",
    "timeout_s": 60,
    "test_item": "motor.check",
    "criteria": {
        "max_temp_c": 80.0,
        "min_move_ratio": 0.5,     # 实测位移 / 指令位移
    },
}


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过电机快筛")
        return ctx.pass_("fake 电机快筛")

    from _common import bench_hw as hw

    cfg = hw.section("motor")
    kp = float(cfg.get("kp") or 30.0)
    kd = float(cfg.get("kd") or 1.0)
    move_rad = float(cfg.get("move_rad") or 0.05)
    move_s = float(cfg.get("move_s") or 1.0)
    max_temp = float(ctx.criteria("max_temp_c", 80.0))

    if not ctx.confirm(f"电机将动作 {move_rad:g} rad，确认转子无负载/周边安全？"):
        return ctx.fail("操作员取消电机动作")

    with hw.motor_bus(ctx) as (controller, motor):
        for _ in range(20):
            if controller.poll(0.1) is not None:
                break
        else:
            return ctx.fail("没有收到状态帧")
        if int(motor.error) not in (0, 1):
            return ctx.fail(f"使能前已有故障码 {motor.error}")
        if max(motor.t_mos, motor.t_coil) >= max_temp:
            return ctx.fail(f"温度 {motor.t_mos}/{motor.t_coil}°C 已达上限")

        q0 = float(motor.position)
        target = q0 + move_rad
        controller.enable(motor)
        ctx.sleep(0.3)
        ctx.info(f"使能完成，目标 {target:.3f} rad")
        try:
            steps = max(1, int(move_s / 0.005))
            for _ in range(steps):
                controller.control_mit(motor, kp=kp, kd=kd, q=target)
                controller.poll(0)
                ctx.sleep(0.005)
        finally:
            controller.disable(motor)
        ctx.sleep(0.2)
        controller.poll(0.1)
        moved = abs(float(motor.position) - q0)
        ctx.info(f"实测位移 {moved:.4f} rad（指令 {move_rad:g} rad）")
        if max(motor.t_mos, motor.t_coil) >= max_temp:
            return ctx.fail("动作后温度超过上限")
        required = move_rad * float(ctx.criteria("min_move_ratio", 0.5))
        ctx.log(f"判据 位移 {moved:.4f} rad ≥ {required:.4f} rad → "
                f"{'PASS' if moved >= required else 'FAIL'}",
                "info" if moved >= required else "warn")
        if moved < required:
            return ctx.fail(f"位移 {moved:.4f} rad 明显小于指令值")
    return ctx.pass_(f"位移 {moved:.4f} rad", data={"moved_rad": moved})


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
