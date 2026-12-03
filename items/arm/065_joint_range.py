# -*- coding: utf-8 -*-
"""关节满行程：逐关节回放教学轨迹，判跟随误差 / 过冲 / 持位抖动。

轨迹来自产线上位机的 `new_arm_joint_range_20261014/traj_j*.csv`，`q` 列是
实测教学轨迹（与旧仓回放口径一致）。回放前先把臂摆到该轨迹的起始位姿。

判据（同旧仓 `_judge_range`）：

- 跟随误差峰值与连续超限帧数；
- 过冲（实测超出指令包络）；
- 回放结束后的持位峰峰值。
"""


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
    
    cfg = hw.section("arm")
    speed = float(ctx.criteria("speed", 1.0))
    hz = float(ctx.criteria("sample_hz", 50.0))
    hold_s = float(ctx.criteria("hold_s", 1.0))
    crit = {name: ctx.criteria(name) for name in (
        "follow_err_fail_rad", "follow_err_frames", "overshoot_fail_rad",
        "hold_window_s", "hold_jitter_fail_rad", "sample_hz")}
    move_speed = float(cfg.get("speed") or 0.2)

    results = []
    failures = []
    with hw.arm_session(ctx, enable=True) as arm:
        for joint in range(1, 8):
            traj = Trajectory(f"joint_range/traj_j{joint}.csv")
            start = traj.at(0.0)
            ctx.info(f"J{joint} 轨迹 {traj.name}，{traj.duration:.2f}s；"
                     f"起始位姿 " + " ".join(f"{v:+.2f}" for v in start))
            ctx.info(f"J{joint} 摆到起始位姿")
            hw.move_near(ctx, arm, start, speed=move_speed)
            ctx.sleep(0.5)
            samples = replay(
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


# ── 本项自带：轨迹 CSV 回放 ────────────────────────────────────────────
# -*- coding: utf-8 -*-
"""教学轨迹回放：读 CSV（t + q1..q7），按时间线性插值下发 `move_js`。

来源：产线上位机的 `new_arm_joint_range_20261014` 轨迹（q 列为实测教学轨迹）。
口径与旧仓一致：PC 侧不做动力学，只发位置 setpoint；固件内置前馈。
"""

import bisect
import csv
import time
from pathlib import Path
from typing import List, Optional, Tuple

try:
    from nexform_bench.paths import data_root
    ROOT = data_root()
except Exception:                      # noqa: BLE001
    ROOT = Path(__file__).resolve().parents[2]
TRAJ_ROOT = ROOT / "assets" / "trajectories"


class Trajectory:
    def __init__(self, name: str):
        path = TRAJ_ROOT / name
        if not path.is_file():
            raise FileNotFoundError(f"缺少轨迹：{path}")
        self.path = path
        self.name = path.name
        times: List[float] = []
        qs: List[List[float]] = []
        dqs: List[List[float]] = []
        with open(path, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            names = reader.fieldnames or []
            for row in reader:
                times.append(float(row["t"]))
                qs.append([float(row[f"q{i}"]) for i in range(1, 8)])
                dqs.append([
                    float(row[f"dq{i}"]) if f"dq{i}" in names
                    else float(row[f"dqd{i}"])
                    for i in range(1, 8)])
        if len(times) < 2:
            raise ValueError(f"轨迹点太少：{path}")
        self.times = times
        self.qs = qs
        self.dqs = dqs

    @property
    def duration(self) -> float:
        return self.times[-1]

    def _lerp(self, values: List[List[float]], t: float) -> List[float]:
        if t <= self.times[0]:
            return list(values[0])
        if t >= self.times[-1]:
            return list(values[-1])
        index = bisect.bisect_right(self.times, t) - 1
        t0, t1 = self.times[index], self.times[index + 1]
        ratio = (t - t0) / (t1 - t0) if t1 > t0 else 0.0
        return [a + (b - a) * ratio
                for a, b in zip(values[index], values[index + 1])]

    def at(self, t: float) -> List[float]:
        """t 时刻的 q（位置）。"""
        return self._lerp(self.qs, t)

    def dq_at(self, t: float) -> List[float]:
        """t 时刻的 dq（速度参考，move_js 必须带）。"""
        return self._lerp(self.dqs, t)


Sample = Tuple[float, float, Optional[List[float]], List[float]]


def replay(ctx, arm, traj: Trajectory, *, speed: float = 1.0,
           sample_hz: float = 50.0, hold_s: float = 0.0,
           on_tick=None) -> List[Sample]:
    """按轨迹回放；返回 [(elapsed, t_cmd, q_act, q_cmd), ...]。

    `speed` > 1 加快（测试用）；`hold_s` 在轨迹结束后继续发最后一个 setpoint。
    """
    speed = max(1e-3, float(speed))
    period = 1.0 / max(5.0, float(sample_hz))
    duration = traj.duration / speed
    t0 = time.monotonic()
    samples: List[Sample] = []
    while True:
        elapsed = time.monotonic() - t0
        if elapsed >= duration + float(hold_s):
            break
        if elapsed < duration:
            t_cmd = min(traj.duration, elapsed * speed)
            q_cmd = traj.at(t_cmd)
            dq_cmd = [value * speed for value in traj.dq_at(t_cmd)]
            # ⚠ 固件 B1 fix：dq 全 0 且目标要动会被拒（ERR{0x03,0x02}）。
            arm.move_js(q_cmd, dq_cmd)
        else:
            # 保持段：把**实测位置**当目标、dq=0，目标差为 0 才不会被拒。
            t_cmd = traj.duration
            state = arm.get_state(refresh=False).value
            q_cmd = list(state.q) if state is not None and state.q else traj.at(traj.duration)
            arm.move_js(q_cmd)
        state = arm.get_state(refresh=False).value
        q_act = list(state.q) if state is not None and state.q else None
        samples.append((elapsed, t_cmd, q_act, q_cmd))
        if on_tick is not None:
            on_tick(elapsed, t_cmd, q_act, q_cmd)
        ctx.sleep(period)
    return samples
