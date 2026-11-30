# -*- coding: utf-8 -*-
"""空载老化：连续回放整臂老化轨迹，监温度/故障，结束回零。

轨迹来自产线上位机的 `traj_aging_all.csv`（约 12.5 s/轮）。
按时长跑（默认 1200 s）或按轮数跑（`cycles > 0` 时优先）。
"""

import time

ITEM = {
    "id": "arm.aging",
    "title": "空载老化",
    "domain": "arm",
    "order": 70,
    "requires": ["stm32"],
    "description": "连续回放老化轨迹，监控线圈温度与故障，结束回零。",
    "timeout_s": 3600,
    "criteria": {
        "duration_s": 1200.0,     # 20 分钟；验证可 --set duration_s=60
        "cycles": 0,              # >0 时按轮数
        "speed": 1.0,
        "sample_hz": 20.0,
        "log_every_s": 30.0,
        # 逐关节线圈温度上限（J1–J7）
        "max_coil_c": [85.0, 85.0, 80.0, 80.0, 75.0, 75.0, 75.0],
    },
}


def _limits(ctx):
    raw = ctx.criteria("max_coil_c", [85.0] * 7)
    if isinstance(raw, (int, float)):
        raw = [float(raw)] * 7
    values = [float(v) for v in raw]
    while len(values) < 7:
        values.append(values[-1])
    return values[:7]


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过空载老化")
        return ctx.pass_("fake 空载老化")

    from _common import bench_hw as hw
    from _common import traj as traj_mod

    cfg = hw.section("arm")
    duration = float(ctx.criteria("duration_s", 1200.0))
    cycles = int(ctx.criteria("cycles", 0))
    speed = float(ctx.criteria("speed", 1.0))
    hz = float(ctx.criteria("sample_hz", 20.0))
    log_every = float(ctx.criteria("log_every_s", 30.0))
    limits = _limits(ctx)
    move_speed = float(cfg.get("speed") or 0.2)

    traj = traj_mod.Trajectory("traj_aging_all.csv")
    one_round = max(0.1, traj.duration / max(speed, 1e-3))
    if cycles > 0:
        rounds_planned = cycles
    else:
        rounds_planned = max(1, int(duration / one_round + 0.999)) if duration > 0 else 0
    ctx.info(f"老化：{traj.name}，{traj.duration:.2f}s/轮，"
             f"计划 {rounds_planned} 轮（时长目标 {duration:g}s，倍率 {speed:g}）")

    if not ctx.confirm(
            f"老化会先摆到折叠起始位姿，再连续回放 {rounds_planned} 轮，"
            "确认活动范围内无人、无障碍？", default=True):
        return ctx.fail("操作员取消空载老化")

    start = traj.at(0.0)
    rounds = 0
    peak = [0.0] * 7
    t0 = time.monotonic()
    next_log = t0 + log_every

    with hw.arm_session(ctx, enable=True) as arm:
        ctx.info("摆到老化起始位姿：" + " ".join(f"{v:+.2f}" for v in start))
        hw.move_near(ctx, arm, start, speed=move_speed)
        ctx.sleep(0.5)

        while True:
            if cycles > 0:
                if rounds >= cycles:
                    break
            elif time.monotonic() - t0 >= duration:
                break
            traj_mod.replay(ctx, arm, traj, speed=speed, sample_hz=hz)
            rounds += 1

            state = hw.state_of(arm)
            if state.faulted:
                return ctx.fail(f"第 {rounds} 轮后故障"
                                f"（fault_axes={list(state.fault_axes)}）")
            hot = []
            for index, joint in enumerate(state.joints[:7]):
                temp = float(getattr(joint, "t_coil", 0.0) or 0.0)
                peak[index] = max(peak[index], temp)
                if temp >= limits[index]:
                    hot.append(f"J{index + 1} {temp:.1f}°C ≥ {limits[index]:g}°C")
            if hot:
                return ctx.fail("线圈温度超限：" + "；".join(hot))
            now = time.monotonic()
            if now >= next_log:
                ctx.info(f"第 {rounds}/{rounds_planned} 轮，"
                         f"{now - t0:.0f}s，最高线圈 {max(peak):.1f}°C")
                next_log = now + log_every

        elapsed = time.monotonic() - t0
        ctx.info(f"老化结束：{rounds} 轮，{elapsed:.0f}s；"
                 f"峰值线圈 " + " ".join(f"{v:.1f}" for v in peak))
        ctx.info("回零")
        arm.home()
        ctx.sleep(0.3)
        state = hw.state_of(arm)
        if not state.enabled:
            return ctx.fail("老化结束回零后未保持使能")

    ctx.log(f"判据 轮数 {rounds} ≥ {rounds_planned} → "
            f"{'PASS' if rounds >= rounds_planned else 'FAIL'}",
            "info" if rounds >= rounds_planned else "warn")
    ctx.log(f"判据 线圈峰值 " + " ".join(f"{v:.1f}°C" for v in peak)
            + " ≤ " + " ".join(f"{v:g}" for v in limits) + " → PASS", "info")
    return ctx.pass_(f"{rounds} 轮 / {elapsed:.0f}s，峰值 {max(peak):.1f}°C",
                     data={"rounds": rounds, "duration_s": round(elapsed, 1),
                           "peak_t_coil_c": [round(v, 1) for v in peak]})


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
