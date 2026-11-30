# -*- coding: utf-8 -*-
"""关节满行程：逐关节回放教学轨迹，判跟随误差 / 过冲 / 持位抖动。

轨迹来自产线上位机的 `new_arm_joint_range_20261014/traj_j*.csv`，`q` 列是
实测教学轨迹（与旧仓回放口径一致）。回放前先把臂摆到该轨迹的起始位姿。

判据（同旧仓 `_judge_range`）：

- 跟随误差峰值与连续超限帧数；
- 过冲（实测超出指令包络）；
- 回放结束后的持位峰峰值。
"""

import math

ITEM = {
    "id": "arm.joint_range",
    "title": "关节满行程",
    "domain": "arm",
    "order": 65,
    "requires": ["stm32"],
    "description": "逐关节回放教学轨迹，判跟随误差/过冲/持位抖动。",
    "timeout_s": 900,
    "criteria": {
        "speed": 1.0,
        "sample_hz": 50.0,
        "hold_s": 1.0,
        "follow_err_fail_rad": 0.15,
        "follow_err_frames": 5,
        "overshoot_fail_rad": 0.1,
        "hold_window_s": 0.5,
        "hold_jitter_fail_rad": 0.05,
    },
}


def _judge(ctx, label, joint, samples, crit):
    index = joint - 1
    acts = [sample[2][index] for sample in samples if sample[2]]
    cmds = [sample[3][index] for sample in samples]
    if len(acts) < 5 or len(cmds) != len(acts):
        return None, [f"{label} 采样不足"]
    errs = [abs(a - c) for a, c in zip(acts, cmds)]
    follow_lim = float(crit["follow_err_fail_rad"])
    frames_lim = max(1, int(crit["follow_err_frames"]))
    peak = max(errs)
    run = run_max = 0
    for err in errs:
        if err > follow_lim:
            run += 1
            run_max = max(run_max, run)
        else:
            run = 0
    overshoot = max(0.0, max(acts) - max(cmds), min(cmds) - min(acts))
    window = int(float(crit["hold_window_s"]) * float(crit["sample_hz"]))
    tail = acts[-max(1, window):]
    hold_pp = max(tail) - min(tail) if tail else 0.0
    metrics = {"follow_err": peak, "frames": run_max,
               "overshoot": overshoot, "hold_pp": hold_pp,
               "samples": len(acts)}
    failures = []
    if run_max >= frames_lim:
        failures.append(f"跟随误差 {peak:.3f} rad > {follow_lim:g}（连续 {frames_lim} 帧）")
    if overshoot > float(crit["overshoot_fail_rad"]):
        failures.append(f"过冲 {overshoot:.3f} rad")
    if hold_pp > float(crit["hold_jitter_fail_rad"]):
        failures.append(f"持位抖动 {hold_pp:.3f} rad")

    ctx.log(f"[{label}] 跟随峰值 {peak:.4f} rad，连续超限 {run_max} 帧，"
            f"过冲 {overshoot:.4f} rad，持位峰峰 {hold_pp:.4f} rad，"
            f"样本 {len(acts)}", "info")
    ctx.log(f"[{label}] 判据 跟随误差 {peak:.4f} ≤ {follow_lim:g} rad → "
            f"{'PASS' if run_max < frames_lim else 'FAIL'}",
            "info" if run_max < frames_lim else "warn")
    ctx.log(f"[{label}] 判据 过冲 {overshoot:.4f} ≤ "
            f"{float(crit['overshoot_fail_rad']):g} rad → "
            f"{'PASS' if overshoot <= float(crit['overshoot_fail_rad']) else 'FAIL'}",
            "info" if overshoot <= float(crit["overshoot_fail_rad"]) else "warn")
    ctx.log(f"[{label}] 判据 持位峰峰 {hold_pp:.4f} ≤ "
            f"{float(crit['hold_jitter_fail_rad']):g} rad → "
            f"{'PASS' if hold_pp <= float(crit['hold_jitter_fail_rad']) else 'FAIL'}",
            "info" if hold_pp <= float(crit["hold_jitter_fail_rad"]) else "warn")
    return metrics, failures


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过关节满行程")
        return ctx.pass_("fake 关节满行程")

    from _common import bench_hw as hw
    from _common import traj as traj_mod

    cfg = hw.section("arm")
    speed = float(ctx.criteria("speed", 1.0))
    hz = float(ctx.criteria("sample_hz", 50.0))
    hold_s = float(ctx.criteria("hold_s", 1.0))
    crit = {name: ctx.criteria(name) for name in (
        "follow_err_fail_rad", "follow_err_frames", "overshoot_fail_rad",
        "hold_window_s", "hold_jitter_fail_rad", "sample_hz")}
    move_speed = float(cfg.get("speed") or 0.2)

    if not ctx.confirm(
            "关节满行程会逐关节回放到接近限位的教学轨迹（J1/J3/J5 约 160°），"
            "前 7 次都会先摆到各自起始位姿。确认活动范围内无人、无障碍？",
            default=True):
        return ctx.fail("操作员取消关节满行程")

    results = []
    failures = []
    with hw.arm_session(ctx, enable=True) as arm:
        for joint in range(1, 8):
            traj = traj_mod.Trajectory(f"joint_range/traj_j{joint}.csv")
            start = traj.at(0.0)
            ctx.info(f"J{joint} 轨迹 {traj.name}，{traj.duration:.2f}s；"
                     f"起始位姿 " + " ".join(f"{v:+.2f}" for v in start))
            ctx.info(f"J{joint} 摆到起始位姿")
            hw.move_near(ctx, arm, start, speed=move_speed)
            ctx.sleep(0.5)
            samples = traj_mod.replay(
                ctx, arm, traj, speed=speed, sample_hz=hz, hold_s=hold_s)
            metrics, problems = _judge(ctx, f"J{joint}", joint, samples, crit)
            if metrics is not None:
                results.append({"joint": joint, **metrics})
            failures.extend(problems)
            if problems:
                ctx.error(f"J{joint} 未通过，停止后续关节")
                break

        ctx.info("满行程结束，回零")
        arm.home()
        ctx.sleep(0.3)

    if failures:
        return ctx.fail("；".join(failures), data={"joints": results})
    return ctx.pass_("7 轴满行程判据通过", data={"joints": results})


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
