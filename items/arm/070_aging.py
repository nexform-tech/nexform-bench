# -*- coding: utf-8 -*-
"""空载老化：连续回放整臂老化轨迹，监温度/故障，结束回零。

轨迹来自产线上位机的 `traj_aging_all.csv`（约 12.5 s/轮）。
按时长跑（默认 1200 s）或按轮数跑（`cycles > 0` 时优先）。

轨迹回放速度默认读运行配置 `arm.trajectory_speed`（即界面上的「轨迹回放
速度」）；`criteria.yaml` / `--set speed=...` 的显式值优先。`speed=0` 表示
自动按固件逐关节 `vel_max` 的硬件上限；正数请求也会被 `vel_max` 封顶。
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
        # None = 用运行配置 arm.trajectory_speed（界面「轨迹回放速度」）；
        # 显式值（criteria.yaml 或 --set speed=...）覆盖界面。
        "speed": None,
        # 按固件逐关节 vel_max 自动封顶；仅调试时可关掉。
        "speed_cap": True,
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
    
    cfg = hw.section("arm")
    duration = float(ctx.criteria("duration_s", 1200.0))
    cycles = int(ctx.criteria("cycles", 0))
    speed_cap = bool(ctx.criteria("speed_cap", True))
    raw_speed = ctx.criteria("speed", None)
    if raw_speed is None:
        raw_ui = cfg.get("trajectory_speed")
        try:
            requested = float(raw_ui) if raw_ui not in (None, "") else 1.0
        except (TypeError, ValueError):
            requested = 1.0
        speed_source = "界面轨迹回放速度"
    else:
        requested = float(raw_speed)
        speed_source = "criteria 覆盖"
    if requested < 0:
        return ctx.fail(f"轨迹回放速度不能为负：{requested:g}")
    auto_speed = requested == 0.0
    hz = float(ctx.criteria("sample_hz", 20.0))
    log_every = float(ctx.criteria("log_every_s", 30.0))
    limits = _limits(ctx)
    move_speed = float(cfg.get("speed") or 0.2)

    traj = Trajectory("traj_aging_all.csv")
    start = traj.at(0.0)
    rounds = 0
    peak = [0.0] * 7

    with hw.arm_session(ctx, enable=True) as arm:
        speed = 1.0 if auto_speed else requested
        cap_note = ""
        if speed_cap:
            try:
                vel_limits = hw.joint_velocity_limits(arm)
                peak_dq = hw.trajectory_peak_dq(traj.dqs)
                cap = hw.trajectory_speed_cap(vel_limits, peak_dq)
                if cap is None:
                    cap_note = "，轨迹无运动，未封顶"
                    speed = 1.0 if auto_speed else requested
                else:
                    cap_speed, cap_joint = cap
                    speed = cap_speed if auto_speed else min(requested, cap_speed)
                    cap_note = (
                        f"，硬件上限 {cap_speed:.2f}×（J{cap_joint + 1} "
                        f"vel_max {vel_limits[cap_joint]:.3f} / "
                        f"峰值 {peak_dq[cap_joint]:.3f} rad/s）")
            except Exception as exc:             # noqa: BLE001
                speed = 2.0 if auto_speed else min(requested, 2.0)
                ctx.warn(f"读不到固件 vel_max（{exc.__class__.__name__}: {exc}）；"
                         f"按保守上限 2×，实际 {speed:g}×")
                cap_note = "，未读到固件 vel_max，保守上限 2×"
        else:
            if auto_speed:
                ctx.warn("speed_cap=false 时 0（自动）没有硬件上限可依，按 1× 跑")
                speed = 1.0
            cap_note = "，speed_cap=false（不按固件 vel_max 封顶）"
        requested_text = "自动（硬件上限）" if auto_speed else f"{requested:g}×"
        ctx.info(f"轨迹回放速度：请求 {requested_text}（{speed_source}）"
                 f"{cap_note}，实际 {speed:.2f}×")

        one_round = max(0.1, traj.duration / max(speed, 1e-3))
        if cycles > 0:
            rounds_planned = cycles
        else:
            rounds_planned = (max(1, int(duration / one_round + 0.999))
                              if duration > 0 else 0)
        ctx.info(f"老化：{traj.name}，{traj.duration:.2f}s/轮，"
                 f"计划 {rounds_planned} 轮（时长目标 {duration:g}s，"
                 f"倍率 {speed:.2f}×）")

        ctx.info("摆到老化起始位姿：" + " ".join(f"{v:+.2f}" for v in start))
        hw.move_near(ctx, arm, start, speed=move_speed)
        ctx.sleep(0.5)
        t0 = time.monotonic()
        next_log = t0 + log_every

        while True:
            if cycles > 0:
                if rounds >= cycles:
                    break
            elif time.monotonic() - t0 >= duration:
                break
            replay(ctx, arm, traj, speed=speed, sample_hz=hz)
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
    ctx.log("判据 线圈峰值 " + " ".join(f"{v:.1f}°C" for v in peak)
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


# ── 本项自带：轨迹 CSV 回放 ────────────────────────────────────────────
# -*- coding: utf-8 -*-
"""教学轨迹回放：读 CSV（t + q1..q7），按时间线性插值下发 `move_js`。

来源：产线上位机的 `new_arm_joint_range_20261014` 轨迹（q 列为实测教学轨迹）。
口径与旧仓一致：PC 侧不做动力学，只发位置 setpoint；固件内置前馈。
"""

import bisect
import csv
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
