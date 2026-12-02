# -*- coding: utf-8 -*-
"""软限位截断：把 J1/J4 推向固件软限位外侧，确认停在限位内。

对应产线上位机 `09_软限位截断.py`（该项在旧仓默认关闭，脚本里显式打开）。
软限位从固件 `0x22` 读回（`JointParam.q_min/q_max`），不写死常量。
"""

import time

ITEM = {
    "id": "arm.soft_limit",
    "title": "软限位截断",
    "domain": "arm",
    "order": 80,
    "requires": ["stm32"],
    "description": "把 J1/J4 推向软限位外侧，确认固件截断在限位内。",
    "timeout_s": 120,
    "criteria": {
        "joints": [1, 4],
        "drive_s": 6.0,
        "drive_hz": 20.0,
        "tol_rad": 0.05,
        "overshoot_rad": 0.2,     # 指令超出限位的距离
    },
}


def _lerp(a, b, ratio):
    return [x + (y - x) * ratio for x, y in zip(a, b)]


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过软限位截断")
        return ctx.pass_("fake 软限位")

    from _common import bench_hw as hw

    joints = [int(v) for v in (ctx.criteria("joints", [1, 4]) or [1, 4])]
    drive_s = max(0.5, float(ctx.criteria("drive_s", 6.0)))
    hz = max(5.0, float(ctx.criteria("drive_hz", 20.0)))
    tol = float(ctx.criteria("tol_rad", 0.05))
    over = float(ctx.criteria("overshoot_rad", 0.2))

    ctx.info(f"参数：关节 {joints}，驱动 {drive_s:g}s，"
             f"容差 {tol:g} rad，指令超出限位 {over:g} rad")
    if not ctx.confirm(
            "软限位会把 J1/J4 推向机械限位（大角度动作），"
            "确认活动范围内无人、无障碍、急停在手？", default=False):
        return ctx.fail("操作员取消软限位测试")

    results = []
    with hw.arm_session(ctx, enable=True) as arm:
        for joint in joints:
            param = arm.params.get_joint_param(joint - 1).value
            q_min = float(param.q_min)
            q_max = float(param.q_max)
            if not q_max > q_min:
                return ctx.fail(f"J{joint} 读不到有效软限位（{q_min}..{q_max}）")
            q0 = hw.q_of(arm)
            target = list(q0)
            target[joint - 1] = q_max + over
            ctx.info(f"J{joint} 软限位 {q_min:+.4f}..{q_max:+.4f} rad；"
                     f"当前 {q0[joint - 1]:+.4f}，指令推向 {target[joint - 1]:+.4f}")

            started = time.monotonic()
            dq_ref = [(b - a) / drive_s for a, b in zip(q0, target)]
            while True:
                elapsed = time.monotonic() - started
                if elapsed >= drive_s:
                    break
                ratio = min(1.0, elapsed / drive_s)
                # 带 dq：固件 B1 fix 会拒绝「dq 全 0 + 目标要动」
                arm.move_js(_lerp(q0, target, ratio), dq_ref)
                ctx.sleep(1.0 / hz)
            state = hw.state_of(arm)
            q = state.q
            got = float(q[joint - 1])
            err = abs(got - q_max)
            ok = err <= tol
            ctx.log(f"判据 J{joint} 停在 {got:+.4f}，软限位 {q_max:+.4f}，"
                    f"偏差 {err:.4f} ≤ {tol:g} rad → {'PASS' if ok else 'FAIL'}",
                    "info" if ok else "warn")
            results.append({"joint": joint, "q": round(got, 6),
                            "limit": round(q_max, 6), "err": round(err, 6),
                            "ok": ok})
            ctx.info(f"J{joint} 回到起点")
            hw.move_near(ctx, arm, q0, speed=0.2)
            ctx.sleep(0.3)
            if not ok:
                return ctx.fail(f"J{joint} 停在 {got:+.4f}，"
                                f"应贴 {q_max:+.4f}±{tol:g}",
                                data={"joints": results})

    return ctx.pass_("J1/J4 均在软限位内截断", data={"joints": results})


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
