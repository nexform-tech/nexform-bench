# -*- coding: utf-8 -*-
"""整臂急停：运动中触发软件急停，检查锁存与收敛，然后复位回原位。

安全性：

- 默认固定在 **J1（基座偏航，重力中性）** 上做，急停后不会自由下坠；
- 测完 `reset()` + `enable()` + `movej(q0)` 回到起点，不让臂停在停住的姿态。
"""

import threading

ITEM = {
    "id": "arm.estop",
    "title": "软件急停 + 复位",
    "domain": "arm",
    "order": 30,
    "requires": ["stm32"],
    "description": "运动中触发急停，检查锁存（mode）、停止后速度是否收敛。",
    "timeout_s": 120,
    "manual_judgement": True,
    "criteria": {
        "latch_mode": 6,        # 固件急停锁存后的 mode
        "settle_s": 2.0,        # 急停后观察窗
        "tail_s": 0.3,          # 取观察窗尾部多长判收敛
        "tail_eps": 0.01,       # 尾部 |dq| 均值上限（rad/s）
    },
}


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过急停动作")
        return ctx.pass_("fake 急停")

    from _common import bench_hw as hw

    cfg = hw.section("arm")
    joint = int(cfg.get("estop_joint") or 1)
    motion = float(cfg.get("estop_motion_rad") or 0.15)
    delay = float(cfg.get("estop_delay_s") or 0.4)
    speed = float(cfg.get("speed") or 0.2)

    with hw.arm_session(ctx, enable=True) as arm:
        q0 = hw.q_of(arm)
        target = list(q0)
        target[joint - 1] += motion
        errors = []

        def move():
            try:
                arm.movej(target, speed=speed)
            except Exception as exc:             # noqa: BLE001 —— 急停后 MOVej 可能被拒
                errors.append(f"{exc.__class__.__name__}: {exc}")

        ctx.info(f"J{joint} 动作 {motion:g} rad，{delay:g}s 后触发急停")
        worker = threading.Thread(target=move, daemon=True)
        worker.start()
        ctx.sleep(delay)

        pre = hw.state_of(arm)
        pre_dq = abs(float(pre.dq[joint - 1])) if pre.dq else 0.0
        arm.emergency_stop()
        ctx.warn(f"已下发急停（触发前 |dq|={pre_dq:.3f} rad/s）")
        worker.join(timeout=3.0)
        if errors:
            ctx.info("动作线程结束：" + "；".join(errors))

        state = hw.state_of(arm)
        latch_mode = int(ctx.criteria("latch_mode", 6))
        latched = int(state.mode) == latch_mode or state.faulted
        ctx.info(f"急停后 mode={state.mode}（{state.mode_name}）"
                 f" faulted={state.faulted}")

        # 收敛：观察窗尾部 |dq| 均值
        settle_s = float(ctx.criteria("settle_s", 2.0))
        tail_s = float(ctx.criteria("tail_s", 0.3))
        samples = []
        t0 = 0.0
        while t0 < settle_s:
            ctx.sleep(0.05)
            t0 += 0.05
            st = hw.state_of(arm)
            if st.dq:
                samples.append(abs(float(st.dq[joint - 1])))
        tail = samples[-max(1, int(tail_s / 0.05)):]
        tail_mean = sum(tail) / len(tail) if tail else 0.0
        ctx.info(f"急停后尾部 |dq| 均值 {tail_mean:.4f} rad/s")

        # 复位 + 回原位，避免臂停在急停姿态
        arm.reset()
        ctx.sleep(0.3)
        arm.enable()
        hw.move_near(ctx, arm, q0, speed=speed, tol=0.06)
        restored = hw.q_of(arm)
        ctx.info(f"已复位并回到起点（|Δq|="
                 f"{max(abs(a - b) for a, b in zip(restored, q0)):.4f} rad）")
        # 急停/复位/回起点后 J4 可能已被自重带出软限位；下一项若直接 movej
        # 会卡在越限位姿上直到超时。这里先把臂恢复到限内。
        hw.ensure_inside_limits(ctx, arm)

    tail_eps = float(ctx.criteria("tail_eps", 0.01))
    ctx.log(f"判据 锁存：mode={state.mode} 期望 {latch_mode} 或 faulted=True → "
            f"{'PASS' if latched else 'FAIL'}", "info" if latched else "warn")
    ctx.log(f"判据 急停前运动 |dq|={pre_dq:.4f} rad/s > 0 → "
            f"{'PASS' if pre_dq > 0 else 'FAIL'}",
            "info" if pre_dq > 0 else "warn")
    ctx.log(f"判据 尾部速度 {tail_mean:.4f} rad/s ≤ {tail_eps:g} → "
            f"{'PASS' if tail_mean <= tail_eps else 'FAIL'}",
            "info" if tail_mean <= tail_eps else "warn")
    if not latched:
        return ctx.fail("急停后未观察到锁存")
    if pre_dq <= 0.0:
        return ctx.fail("急停前未观察到运动（|dq| 为 0），本项无判别力")
    if tail_mean > tail_eps:
        return ctx.fail(f"急停后尾部速度 {tail_mean:.4f} rad/s 未收敛")
    return ctx.pass_(f"锁存正常，尾部 |dq|={tail_mean:.4f}",
                     data={"tail_dq": tail_mean, "pre_dq": pre_dq})


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
