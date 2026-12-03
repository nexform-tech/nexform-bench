# -*- coding: utf-8 -*-
"""教学轨迹回放：读 CSV（t + q1..q7），按时间线性插值下发 `move_js`。

来源：产线上位机的 `new_arm_joint_range_20261014` 轨迹（q 列为实测教学轨迹）。
口径与旧仓一致：PC 侧不做动力学，只发位置 setpoint；固件内置前馈。
"""
from __future__ import annotations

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
