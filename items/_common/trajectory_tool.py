# -*- coding: utf-8 -*-
"""`litearm-tool-trajectory` 的薄适配层。

录制、零重力会话、`joint_follow` 流式回放、进近/保持都交给
`litearm-tool-trajectory`（v0.1.0+）。本模块只做重复定位需要的那一点
数据加工：

- 从录制轨迹末尾切出稳定窗口，算测量点与峰峰值；
- 生成"测量点之前"的 approach 轨迹；
- 由 approach 直接生成反向轨迹（原路返回）；
- 生成单点持位轨迹；
- 软限位 / 速度检查、读数 CSV。

不重新实现采样或流式播放。
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Sequence

from . import bench_hw as hw


def load():
    """按 `sdk_paths` 导入轨迹工具，并校验来源与版本。"""
    hw.ensure_sdk_paths()
    try:
        import litearm_tool_trajectory as tool
    except ImportError as exc:
        raise RuntimeError(
            "未找到 litearm-tool-trajectory。它应随仓在 "
            "sdk/litearm-tool-trajectory/src，或装进运行环境。") from exc
    missing = [name for name in ("record", "play", "Trajectory", "Sample")
               if not hasattr(tool, name)]
    if missing:
        raise RuntimeError(
            "litearm-tool-trajectory 版本过旧，缺少 "
            + "、".join(missing)
            + "；需要 v0.1.0 或更新版本")
    hw.verify_origin(tool, "litearm-tool-trajectory")
    return tool


def window(trajectory, stable_s: float):
    """取轨迹末尾 `stable_s` 秒的稳定窗口。

    返回 `(window_start_t, contact_q, peak_to_peak, sample_count)`。
    """
    samples = list(trajectory.samples)
    if not samples:
        raise ValueError("录制轨迹没有样本")
    span = max(0.0, float(stable_s))
    start = max(samples[0].t, samples[-1].t - span)
    hold = [sample for sample in samples if sample.t >= start]
    if not hold:
        raise ValueError("稳定窗口内没有样本")
    n = int(trajectory.n_joints)
    if any(len(sample.q) != n for sample in hold):
        raise ValueError("稳定窗口内样本轴数不一致")
    mean = tuple(sum(sample.q[i] for sample in hold) / len(hold)
                 for i in range(n))
    peak = max(max(sample.q[i] for sample in hold)
               - min(sample.q[i] for sample in hold)
               for i in range(n))
    return start, mean, peak, len(hold)


def approach(tool, trajectory, window_start: float, contact_q):
    """测量点之前的 approach 轨迹，末尾补一帧测量点。"""
    samples = [sample for sample in trajectory.samples
               if sample.t < window_start]
    if not samples:
        raise ValueError("录制过短：测量点之前没有样本")
    samples.append(tool.Sample(
        t=float(window_start), q=contact_q,
        dq=(0.0,) * int(trajectory.n_joints)))
    return tool.Trajectory(
        samples=samples,
        n_joints=int(trajectory.n_joints),
        source="repeat_approach",
        rate_hz=trajectory.rate_hz,
        created=trajectory.created,
        firmware=trajectory.firmware,
    )


def reverse(tool, forward):
    """把 approach 反转成"测量点 → 起点"的反向轨迹。"""
    samples = list(forward.samples)
    if len(samples) < 2:
        raise ValueError("轨迹帧数不足，无法反向")
    t_end = samples[-1].t
    rev = [tool.Sample(t=t_end - sample.t, q=sample.q,
                       dq=tuple(-value for value in sample.dq))
           for sample in reversed(samples)]
    return tool.Trajectory(
        samples=rev,
        n_joints=int(forward.n_joints),
        source="repeat_reverse",
        rate_hz=forward.rate_hz,
        created=forward.created,
        firmware=forward.firmware,
    )


def hold(tool, q, n_joints: int, rate_hz: float | None = None):
    """单点持位轨迹：让工具的 `play(hold=True)` 在测量点做最终 movej 保持。"""
    return tool.Trajectory(
        samples=[tool.Sample(t=0.0, q=tuple(q),
                             dq=(0.0,) * int(n_joints))],
        n_joints=int(n_joints),
        source="repeat_hold",
        rate_hz=rate_hz,
    )


def joint_span(samples: Sequence) -> float:
    """所有关节里最大的行程（rad）。"""
    items = list(samples)
    if not items:
        return 0.0
    n = len(items[0].q)
    return max((max(sample.q[i] for sample in items)
                - min(sample.q[i] for sample in items))
               for i in range(n))


def max_abs_dq(samples: Sequence) -> float:
    """录制样本里最大的 |dq|（rad/s）。"""
    items = list(samples)
    if not items:
        return 0.0
    return max(max(abs(value) for value in sample.dq) for sample in items)


def limits_violation(params, samples: Sequence,
                     margin: float = 0.0) -> list[str]:
    """返回越固件软限位的描述；空列表 = 全部在限内。"""
    items = list(samples)
    if not items:
        return []
    bad: list[str] = []
    for index, param in enumerate(params):
        if index >= len(items[0].q):
            break
        lo = float(param.q_min) + float(margin)
        hi = float(param.q_max) - float(margin)
        low = min(sample.q[index] for sample in items)
        high = max(sample.q[index] for sample in items)
        if low < lo or high > hi:
            bad.append(f"J{index + 1}∈[{low:+.3f},{high:+.3f}] "
                       f"超出 [{lo:+.3f},{hi:+.3f}]")
    return bad


def save(trajectory, path) -> Path:
    """把工具轨迹落成 JSON Lines；父目录不存在则创建。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    trajectory.save(path)
    return path


def write_readings(path, rows: Sequence[dict]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write("round,reading_mm\n")
        for row in rows:
            fh.write(f"{int(row['round'])},{float(row['reading_mm']):.6f}\n")
    return path


def spread_mm(readings: Sequence[float]) -> float:
    values = list(readings)
    if not values:
        return 0.0
    return max(values) - min(values)


def finite(values: Sequence[float]) -> bool:
    return all(math.isfinite(float(v)) for v in values)
