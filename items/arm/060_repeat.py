# -*- coding: utf-8 -*-
"""重复定位精度：零重力拖动示教 → 轨迹复现 → 千分表人工读数 → 自动算极差。

口径与旧产线 `07_重复定位精度.py` / `DeliveryRunner._run_repeat`（TC-FAC-007）一致：

1. 操作员托稳机械臂后进入零重力，把末端拖到**顶住千分表**并保持；
   录制 `record_s` 秒的关节轨迹（默认 15 s，尾部静止自动裁剪）。
2. 读第一次千分表值（拖动到位基准）。
3. 按时间轴复现 `cycles` 次（默认 3 次，倍率 `replay_speed`），
   每次复现结束再读一次千分表。
4. 共 4 个读数，极差（残差）≤ `max_range_mm`（默认 0.5 mm）判 PASS。

复现结束与人工读数期间持续按 `hold_hz` 重发终点 setpoint：固件 0.1 s 收不到
命令就 fail-soft，J2 等承重关节会下坠，把千分表读数带偏。

安全性：只做零重力拖动与本轨迹复现；需要有人扶稳、急停在手；结束时不失能。

单脚本运行时必须交互输入千分表读数（`--yes` 不会自动填读数，非交互终端直接判失败）。
"""
import bisect
import csv
import threading
import time
from pathlib import Path
from typing import List, Optional, Tuple

ITEM = {
    "id": "arm.repeat",
    "title": "重复定位精度",
    "domain": "arm",
    "order": 60,
    "requires": ["stm32"],
    "description": "零重力拖动录制轨迹，复现 N 次，千分表人工读数并自动算极差。",
    "timeout_s": 900,
    "criteria": {
        "cycles": 3,              # 复现次数（连同基准共 4 个读数）
        "record_s": 15.0,         # 零重力拖动录制窗口
        "sample_hz": 50.0,
        "replay_speed": 0.5,
        "settle_s": 0.5,          # 复现完成后静置再读数
        "enter_settle_s": 0.3,    # 进零重力后等操作员托住
        "min_travel_rad": 0.02,   # 录制期间至少要有这么多关节行程
        "hold_hz": 20.0,
        "max_range_mm": 0.5,      # 千分表读数极差上限
        "reading_min_mm": -100.0,
        "reading_max_mm": 100.0,
    },
}


class _HoldPosition:
    """人工读数期间按固定 setpoint 重发 move_js，避免固件看门狗 fail-soft。

    `move_js` 要求 ≥10 Hz；默认 20 Hz。目标取轨迹终点（顶住千分表的姿态），
    不跟随实测值 —— 跟随实测会让重力静差一拍一拍累积。
    """

    def __init__(self, ctx, arm, q, hz=20.0):
        self.ctx = ctx
        self.arm = arm
        self.q = [float(v) for v in q]
        self.hz = max(10.0, float(hz))
        self._stop = threading.Event()
        self._thread = None
        self._warned = False

    def _pump(self):
        zeros = [0.0] * len(self.q)
        while not self._stop.wait(1.0 / self.hz):
            try:
                self.arm.move_js(self.q, zeros)
            except Exception as exc:             # noqa: BLE001 —— 单帧失败不中断
                if not self._warned:
                    self._warned = True
                    self.ctx.warn(f"持位帧重发失败（继续尝试）："
                                  f"{exc.__class__.__name__}: {exc}")

    def __enter__(self):
        self._thread = threading.Thread(target=self._pump, name="repeat-hold",
                                        daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        return False


def _max_travel(samples):
    if not samples:
        return 0.0
    qs = [q for _t, q in samples]
    return max(max(q[i] for q in qs) - min(q[i] for q in qs)
               for i in range(len(qs[0])))


def _trim_static_tail(samples, *, eps=1e-4, keep_s=0.5):
    """裁掉拖动结束后的长静止尾段（操作员顶住千分表等待录制窗口结束）。

    保留最后一次动作后 `keep_s` 秒；轨迹终点仍是顶住千分表的姿态。
    不裁的话复现会白跑一段十几秒的静止保持。
    """
    if len(samples) < 3:
        return samples
    last = 0
    for index in range(1, len(samples)):
        if any(abs(samples[index][1][joint] - samples[index - 1][1][joint]) > eps
               for joint in range(len(samples[index][1]))):
            last = index
    end = samples[last][0] + max(0.0, float(keep_s))
    trimmed = [sample for sample in samples if sample[0] <= end]
    return trimmed if len(trimmed) >= 3 else samples


def _read_mm(ctx, question, lo, hi):
    value = ctx.ask_number(question, default=0.0, minimum=lo, maximum=hi,
                           decimals=3, unit="mm")
    return None if value is None else float(value)


class Trajectory:
    """零重力拖动录制的关节轨迹：时间轴 + q + dq。"""

    @classmethod
    def from_samples(cls, times, qs, *, name: str = "recorded") -> "Trajectory":
        """把零重力拖动录制的 ``(t, q)`` 样本做成可回放的轨迹。

        - 重复/过近的时间戳先去掉，时间轴从 0 起；
        - 至少 3 个点，否则抛 ``ValueError``（凑不出可回放的 dq）；
        - dq 由中心差分得到（端点用单侧差分），与旧产线 ``traj_from_samples``
          口径一致。
        """
        t: List[float] = []
        Q: List[List[float]] = []
        for stamp, q in zip(times, qs):
            values = [float(v) for v in q]
            if len(values) != 7:
                raise ValueError(f"录制样本的 q 该是 7 个关节，实际 {len(values)}")
            stamp = float(stamp)
            if t and stamp - t[-1] <= 1e-6:
                continue
            t.append(stamp)
            Q.append(values)
        if len(t) < 3:
            raise ValueError(f"录制样本太少（去重后 {len(t)} 点），凑不出可回放的轨迹")
        t0 = t[0]
        t = [value - t0 for value in t]
        obj = cls.__new__(cls)
        obj.path = None
        obj.name = str(name)
        obj.times = t
        obj.qs = Q
        obj.dqs = _finite_difference(t, Q)
        return obj

    def save_csv(self, path) -> Path:
        """把 ``t/q/dq`` 落成 CSV（与 ``Trajectory`` 读取格式一致），返回路径。"""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["t"] + [f"q{i}" for i in range(1, 8)]
                            + [f"dq{i}" for i in range(1, 8)])
            for stamp, q, dq in zip(self.times, self.qs, self.dqs):
                writer.writerow([f"{stamp:.6f}"]
                                + [f"{value:.6f}" for value in q]
                                + [f"{value:.6f}" for value in dq])
        return path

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


def _finite_difference(times: List[float],
                       qs: List[List[float]]) -> List[List[float]]:
    """对 ``qs`` 按时间做中心差分（端点单侧），返回与样本等长的 dq。"""
    n = len(times)
    out: List[List[float]] = [[0.0] * 7 for _ in range(n)]
    if n < 2:
        return out
    for index in range(n):
        if index == 0:
            lo, hi = 0, 1
        elif index == n - 1:
            lo, hi = n - 2, n - 1
        else:
            lo, hi = index - 1, index + 1
        span = times[hi] - times[lo]
        if abs(span) <= 1e-9:
            continue
        out[index] = [(qs[hi][joint] - qs[lo][joint]) / span
                      for joint in range(7)]
    return out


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


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过重复定位")
        return ctx.pass_("fake 重复定位")

    from _common import bench_hw as hw

    cfg = hw.section("arm")
    move_speed = float(cfg.get("speed") or 0.2)
    cycles = max(1, int(ctx.criteria("cycles", 3)))
    record_s = max(0.1, float(ctx.criteria("record_s", 15.0)))
    hz = max(5.0, float(ctx.criteria("sample_hz", 50.0)))
    replay_speed = max(0.05, float(ctx.criteria("replay_speed", 0.5)))
    settle = max(0.0, float(ctx.criteria("settle_s", 0.5)))
    enter_settle = max(0.0, float(ctx.criteria("enter_settle_s", 0.3)))
    min_travel = max(0.0, float(ctx.criteria("min_travel_rad", 0.02)))
    hold_hz = max(10.0, float(ctx.criteria("hold_hz", 20.0)))
    limit_mm = float(ctx.criteria("max_range_mm", 0.5))
    reading_min = float(ctx.criteria("reading_min_mm", -100.0))
    reading_max = float(ctx.criteria("reading_max_mm", 100.0))

    if not ctx.confirm(
            "确认：千分表已装好并对准末端、机械臂有人托稳、急停在手，"
            "开始零重力拖动录制？", default=False):
        return ctx.fail("操作员取消重复定位")

    readings = []
    with hw.arm_session(ctx, enable=True) as arm:
        state = hw.state_of(arm)
        if state.faulted:
            return ctx.fail(f"整臂有故障：fault_axes={list(state.fault_axes)}")
        if not state.enabled:
            arm.enable()
            ctx.sleep(0.3)
            state = hw.state_of(arm)
            if not state.enabled:
                return ctx.fail("使能未生效")

        # ── 1. 零重力拖动录制 ────────────────────────────────────────────
        ctx.info(f"进入零重力：请在 {record_s:g} s 内把末端拖到顶住千分表并"
                 "保持不动，录制结束自动退出零重力")
        samples = []
        with arm.zero_g():
            ctx.sleep(enter_settle)
            t0 = time.monotonic()
            next_log = 5.0
            while True:
                elapsed = time.monotonic() - t0
                if elapsed >= record_s:
                    break
                try:
                    current = arm.get_state(refresh=False).value
                except Exception:                # noqa: BLE001 —— 单帧读失败跳过
                    current = None
                q = list(current.q) if current is not None and current.q else []
                if len(q) == 7:
                    samples.append((time.monotonic() - t0, q))
                if elapsed >= next_log:
                    ctx.info(f"录制中… {elapsed:.0f}/{record_s:g}s")
                    ctx.progress(min(1.0, elapsed / record_s),
                                 f"零重力录制 {elapsed:.0f}/{record_s:g}s")
                    next_log += 5.0
                ctx.sleep(1.0 / hz)

        if len(samples) < 3:
            return ctx.fail(f"录制样本太少（{len(samples)} 点），无法复现")
        raw_span = samples[-1][0] - samples[0][0]
        samples = _trim_static_tail(samples)
        trimmed_span = samples[-1][0] - samples[0][0]
        if trimmed_span < raw_span - 0.1:
            ctx.info(f"已裁掉尾部静止 {raw_span - trimmed_span:.1f}s"
                     f"（复现 {trimmed_span:.1f}s）")
        travel = _max_travel(samples)
        if travel < min_travel:
            return ctx.fail(f"未检测到拖动（最大关节行程 {travel:.4f} rad "
                            f"< {min_travel:g} rad）")
        times = [t for t, _q in samples]
        qs = [q for _t, q in samples]
        try:
            traj = Trajectory.from_samples(times, qs, name="repeat_drag")
        except ValueError as exc:
            return ctx.fail(str(exc))
        ctx.info(f"录制完成：{traj.duration:.2f}s / {len(traj.qs)} 帧，"
                 f"最大关节行程 {travel:.3f} rad")

        q_hold = list(traj.qs[-1])
        # 基准读数期间按「退出零重力时的实测位形」持位：它满足固件
        # 「目标≈实测」的零 dq 守卫，不会因为跟随残差被拒。
        q_baseline = hw.q_of(arm)
        if ctx.run_dir is not None:
            try:
                path = traj.save_csv(Path(ctx.run_dir) / "trajectories"
                                     / "repeat_drag.csv")
                ctx.info(f"录制轨迹已保存：{path}")
            except OSError as exc:               # noqa: BLE001 —— 证据可缺失
                ctx.warn(f"录制轨迹保存失败：{exc.__class__.__name__}: {exc}")

        # ── 2. 基准读数 ──────────────────────────────────────────────────
        ctx.info("已退出零重力；保持末端顶住千分表（持续重发持位帧），请读基准值")
        with _HoldPosition(ctx, arm, q_baseline, hold_hz):
            baseline = _read_mm(
                ctx, "拖动到位，读千分表当前值（建议先在该位置归零）",
                reading_min, reading_max)
        if baseline is None:
            return ctx.fail("操作员取消基准千分表读数")
        readings.append(baseline)
        ctx.info(f"基准读数：{baseline:.3f} mm")

        # ── 3. 轨迹复现 + 每次读数 ───────────────────────────────────────
        for index in range(1, cycles + 1):
            # 每轮都从轨迹起点开始：回放首帧的 dq 可能为 0（拖动前静止），
            # 从终点直接跳首发会被固件拒（dq=0 且目标要动）。先缓移回起点，
            # 首帧目标≈实测位形，也不会突然大跨步撞千分表。
            ctx.info(f"第 {index}/{cycles} 次复现：缓移回轨迹起点")
            hw.move_near(ctx, arm, traj.at(0.0), speed=move_speed)
            ctx.info(f"第 {index}/{cycles} 次轨迹复现：{traj.duration:.2f}s，"
                     f"倍率 {replay_speed:g}")
            replay(ctx, arm, traj, speed=replay_speed, sample_hz=hz)
            state = hw.state_of(arm)
            if state.faulted:
                return ctx.fail(f"第 {index} 次复现后故障："
                                f"fault_axes={list(state.fault_axes)}")
            if not state.enabled:
                return ctx.fail(f"第 {index} 次复现后未保持使能")
            with _HoldPosition(ctx, arm, q_hold, hold_hz):
                if settle > 0:
                    ctx.sleep(settle)
                value = _read_mm(
                    ctx, f"第 {index}/{cycles} 次复现完成，读千分表（mm）",
                    reading_min, reading_max)
            if value is None:
                return ctx.fail(f"操作员取消第 {index} 次千分表读数")
            readings.append(value)
            spread_now = max(readings) - min(readings)
            ctx.info(f"第 {index}/{cycles} 次读数 {value:.3f} mm，"
                     f"当前极差 {spread_now:.3f} mm")
            ctx.progress(index / cycles, f"第 {index}/{cycles} 次")

    # ── 4. 自动判极差 ────────────────────────────────────────────────────
    spread_mm = max(readings) - min(readings)
    ok = spread_mm <= limit_mm
    ctx.log(f"判据 千分表读数极差 {spread_mm:.3f} mm ≤ {limit_mm:g} mm → "
            f"{'PASS' if ok else 'FAIL'}", "info" if ok else "warn")
    data = {
        "readings_mm": [round(v, 3) for v in readings],
        "spread_mm": round(spread_mm, 3),
        "limit_mm": limit_mm,
        "cycles": cycles,
        "record_s": round(record_s, 2),
        "trajectory_s": round(traj.duration, 2),
        "frames": int(len(traj.qs)),
    }
    detail = (f"录制 {data['trajectory_s']:g}s，复现 {cycles} 次，千分表读数 "
              f"{data['readings_mm']} mm，极差 {spread_mm:.3f} mm")
    if not ok:
        return ctx.fail(detail + f" > 上限 {limit_mm:g} mm", data=data)
    return ctx.pass_(detail + f" ≤ {limit_mm:g} mm", data=data)


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
