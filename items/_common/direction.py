# -*- coding: utf-8 -*-
"""方向检查的纯判据：单步规划与编码器分类。

从产线脚本 ``04_方向检查.py`` 抽出的无硬件部分，便于单测：

- :func:`plan_step` —— 从基准位形只推一个关节一步；方向优先 +step，
  贴近上限时改推 −step，两边余地都不够（< ``min_step_rad``）则跳过。
- :func:`classify` —— 实测位移 → 结论：装反 > 没动 > 串扰 > 通过。

只用标准库：不装 numpy 时编码器判据仍可用，IMU 才需要 numpy。
固件软限位是**协议常量**（与固件/URDF 同步），不是现场可调参数。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

RAD2DEG = 180.0 / math.pi
DEG2RAD = math.pi / 180.0

#: 实测位移至少达到指令位移的这个比例，才算「确实动了」。
ENC_MIN_TRAVEL_RATIO = 0.5
#: 一步至少推这么多（度）才值得下结论；两边余地都不够就跳过该关节。
MIN_STEP_DEG = 1.0
MIN_STEP_RAD = MIN_STEP_DEG * DEG2RAD
#: 非目标关节的实测位移超过这个值 → 报「轴序 / 映射可疑」。
CROSSTALK_TOL_DEG = 1.0

#: 固件软限位（rad）。换固件/URDF 限位后必须同步这里。
FW_QMIN = (-2.809547, -1.727547, -2.809547, -3.071547,
           -2.809547, -1.553547, -1.553547)
FW_QMAX = (2.809547, 1.727547, 2.809547, 0.017547,
           2.809547, 1.553547, 1.553547)

STATUS_PASS = "pass"
STATUS_REVERSED = "reversed"
STATUS_NO_MOVE = "no_move"
STATUS_CROSSTALK = "crosstalk"
STATUS_TEXT = {
    STATUS_PASS: "方向正确",
    STATUS_REVERSED: "方向相反（装反）",
    STATUS_NO_MOVE: "几乎没动",
    STATUS_CROSSTALK: "自身正确，但带动了别的关节",
}


@dataclass
class JointVerdict:
    joint: int
    cmd_deg: float
    real_deg: Optional[float]
    status: str
    crosstalk_joint: Optional[int] = None
    crosstalk_deg: float = 0.0

    @property
    def label(self) -> str:
        return f"J{self.joint + 1}"

    @property
    def text(self) -> str:
        return STATUS_TEXT.get(self.status, self.status)


def plan_step(joint: int, q_base: Sequence[float], step_rad: float,
              q_min: Sequence[float], q_max: Sequence[float],
              min_step_rad: float = MIN_STEP_RAD) -> Tuple[List[float], float]:
    """从基准姿态 ``q_base`` 出发只给这一关节推一步；返回 ``(target_q, delta)``。"""
    target = [float(v) for v in q_base]
    step = abs(float(step_rad))
    room_up = float(q_max[joint] - q_base[joint])
    room_dn = float(q_base[joint] - q_min[joint])
    if room_up >= step or (room_up >= room_dn and room_up >= min_step_rad):
        delta = min(step, room_up)
    elif room_dn >= min_step_rad:
        delta = -min(step, room_dn)
    else:
        delta = 0.0
    target[joint] = float(q_base[joint] + delta)
    return target, float(delta)


def classify(joint: int, cmd_delta: float, dq: Sequence[float], *,
             crosstalk_tol_rad: float,
             min_travel_ratio: float = ENC_MIN_TRAVEL_RATIO) -> JointVerdict:
    """给一个关节的实测位移下结论：装反 > 没动 > 串扰 > 通过。"""
    crosstalk_joint = None
    crosstalk = 0.0
    for i, value in enumerate(dq):
        if i == joint:
            continue
        if abs(float(value)) > crosstalk:
            crosstalk = abs(float(value))
            crosstalk_joint = i

    real = float(dq[joint])
    need = abs(cmd_delta) * min_travel_ratio
    if abs(real) < need:
        status = STATUS_NO_MOVE
    elif cmd_delta * real < 0.0:
        status = STATUS_REVERSED
    elif crosstalk > crosstalk_tol_rad:
        status = STATUS_CROSSTALK
    else:
        status = STATUS_PASS
    return JointVerdict(
        joint=joint,
        cmd_deg=cmd_delta * RAD2DEG,
        real_deg=real * RAD2DEG,
        status=status,
        crosstalk_joint=None if status == STATUS_NO_MOVE else crosstalk_joint,
        crosstalk_deg=0.0 if status == STATUS_NO_MOVE else crosstalk * RAD2DEG,
    )
