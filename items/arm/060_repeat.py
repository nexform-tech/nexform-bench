# -*- coding: utf-8 -*-
"""重复定位：在 A/B 两个位姿间往返，统计每次回到 A 时 **TCP 位置**的最大散布。

口径与旧产线一致：TCP 三轴极差的欧氏合成 ≤ `max_range_mm`（默认 0.5 mm）。
用 TCP 而不是关节角：关节角受 `movej` 到位容差（0.03 rad）支配，拿它当判据
会把"到位容差"测成"重复性"。
"""

import math

ITEM = {
    "id": "arm.repeat",
    "title": "重复定位精度",
    "domain": "arm",
    "order": 60,
    "requires": ["stm32"],
    "description": "A/B 往返 N 次，统计回 A 时 TCP 位置最大散布（mm）。",
    "timeout_s": 300,
    "criteria": {
        "cycles": 5,
        "settle_s": 0.8,
        "max_range_mm": 0.5,      # 旧产线默认；真机标定后再收紧
    },
}


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过重复定位")
        return ctx.pass_("fake 重复定位")

    from _common import bench_hw as hw

    cfg = hw.section("arm")
    pose_a = hw.pose("test_a", ctx)
    pose_b = hw.pose("test_b", ctx)
    speed = float(cfg.get("speed") or 0.2)
    cycles = int(ctx.criteria("cycles", 5))
    settle = float(ctx.criteria("settle_s", 0.8))

    positions = []
    joint_samples = []
    with hw.arm_session(ctx, enable=True) as arm:
        arm.movej(pose_a, speed=speed)
        ctx.sleep(settle)
        for index in range(cycles):
            arm.movej(pose_b, speed=speed)
            ctx.sleep(settle)
            arm.movej(pose_a, speed=speed)
            ctx.sleep(settle)
            tcp = hw.tcp_of(arm)
            if tcp is None:
                return ctx.fail("读不到 TCP，无法统计重复性")
            positions.append(tcp)
            joint_samples.append(hw.q_of(arm))
            ctx.info(f"第 {index + 1} 次 TCP=(x {tcp[0]:+.5f}, y {tcp[1]:+.5f}, "
                     f"z {tcp[2]:+.5f}) m")
            ctx.progress((index + 1) / cycles, f"第 {index + 1}/{cycles} 次")

    ranges_mm = [max(p[i] for p in positions) - min(p[i] for p in positions)
                 for i in range(3)]
    spread_mm = math.sqrt(sum(value * value for value in ranges_mm))
    joint_ranges = [max(q[i] for q in joint_samples)
                    - min(q[i] for q in joint_samples)
                    for i in range(len(joint_samples[0]))]
    ctx.info("TCP 极差(mm)：" + "  ".join(f"{v:.4f}" for v in ranges_mm))
    ctx.info("关节角极差(rad，仅参考)：" + "  ".join(f"{v:.5f}" for v in joint_ranges))

    limit = float(ctx.criteria("max_range_mm", 0.5))
    ctx.log(f"判据 TCP 散布 {spread_mm:.4f} mm ≤ {limit:g} mm → "
            f"{'PASS' if spread_mm <= limit else 'FAIL'}",
            "info" if spread_mm <= limit else "warn")
    if spread_mm > limit:
        return ctx.fail(f"TCP 散布 {spread_mm:.4f} mm 超过 {limit:g} mm",
                        data={"ranges_mm": ranges_mm, "spread_mm": spread_mm})
    return ctx.pass_(f"TCP 散布 {spread_mm:.4f} mm",
                     data={"ranges_mm": ranges_mm, "spread_mm": spread_mm})


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
