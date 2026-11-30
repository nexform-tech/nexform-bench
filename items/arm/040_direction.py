# -*- coding: utf-8 -*-
"""方向检查：逐轴小幅动作，确认转向与期望一致、其它轴无明显串扰。"""

import math

ITEM = {
    "id": "arm.direction",
    "title": "方向检查",
    "domain": "arm",
    "order": 40,
    "requires": ["stm32"],
    "description": "逐轴动作 ±step，检查转向符号与非目标轴串扰。",
    "timeout_s": 600,
    "criteria": {
        "crosstalk_tol_deg": 1.0,
        "settle_s": 0.5,
    },
}


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过方向检查")
        return ctx.pass_("fake 方向检查")

    from _common import bench_hw as hw

    cfg = hw.section("arm")
    directions = [int(v) for v in (cfg.get("directions") or [])]
    if len(directions) != 7:
        ctx.skip("config/hardware.yaml 未配置 arm.directions（7 个 +1/-1）")
    step = float(cfg.get("step_rad") or 0.05)
    speed = float(cfg.get("speed") or 0.2)
    settle = float(ctx.criteria("settle_s", 0.5))
    tol = math.radians(float(ctx.criteria("crosstalk_tol_deg", 1.0)))

    with hw.arm_session(ctx, enable=True) as arm:
        q0 = hw.q_of(arm)
        failures = []
        max_crosstalk = 0.0
        for index, sign in enumerate(directions):
            target = list(q0)
            target[index] += sign * step
            arm.movej(target, speed=speed)
            ctx.sleep(settle)
            q1 = hw.q_of(arm)
            delta = [q1[i] - q0[i] for i in range(len(q0))]
            crosstalk = max(
                (abs(delta[i]) for i in range(len(delta)) if i != index),
                default=0.0)
            max_crosstalk = max(max_crosstalk, crosstalk)
            ctx.info(f"J{index + 1}: Δq={delta[index]:+.4f} rad "
                     f"（期望 {sign:+d}），串扰 {math.degrees(crosstalk):.3f}°")
            if delta[index] * sign <= 0:
                failures.append(f"J{index + 1} 转向与期望相反")
            if crosstalk > tol:
                failures.append(f"J{index + 1} 串扰 {math.degrees(crosstalk):.2f}° 超限")
            arm.movej(q0, speed=speed)
            ctx.sleep(settle)
        ctx.log(f"判据 最大串扰 {math.degrees(max_crosstalk):.3f}° ≤ "
                f"{math.degrees(tol):.3f}° → "
                f"{'PASS' if max_crosstalk <= tol else 'FAIL'}",
                "info" if max_crosstalk <= tol else "warn")
        if failures:
            return ctx.fail("；".join(failures))
    return ctx.pass_("方向与串扰检查通过")


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
