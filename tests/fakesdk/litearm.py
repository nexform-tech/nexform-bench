# -*- coding: utf-8 -*-
"""测试用假 litearm —— 只实现测试项用到的那一块，不碰任何设备。

目的：让真实测试项的**完整逻辑**（判据、状态采样、安全回调）在离线下跑一遍，
而不是靠 `if ctx.fake: return` 短路掉。
"""
from __future__ import annotations

import os
import threading
import time

FIRMWARE_PREFIX = "Litearm"
MIN_FW = (1, 5, 0)


def find_cdc_port():
    return "/dev/fake-stm32"


def _fails(name: str) -> bool:
    return name in os.environ.get("FAKESDK_FAIL", "").split(",")


class _Joint:
    def __init__(self):
        self.q = 0.0
        self.dq = 0.0
        self.tau = 0.0
        self.t_mos = 30.0
        self.t_coil = 30.0
        self.err = 0


class RobotState:
    def __init__(self, q, dq, enabled, mode):
        self.mode = int(mode)
        self.mode_name = {6: "ESTOP", 1: "ENABLED"}.get(
            self.mode, "ENABLED" if enabled else "DISABLED")
        self.flags = 0
        self.seq = 0
        self.joint_fault = 0
        self.flag_names = []
        self.fault_reason = []
        self.drop_hold_reason = 0
        self.joints = [_Joint() for _ in range(7)]
        for joint in self.joints:
            # DM 状态字：1 = 使能正常，0 = 未使能；自动标零的使能判据要求全 1。
            joint.err = 1 if enabled else 0
        for index, value in enumerate(q):
            self.joints[index].q = float(value)
        for index, value in enumerate(dq):
            self.joints[index].dq = float(value)
        self._enabled = bool(enabled)

    @property
    def n(self):
        return 7

    @property
    def enabled(self):
        return self._enabled

    @property
    def cart_busy(self):
        return False

    @property
    def q(self):
        return [joint.q for joint in self.joints]

    @property
    def dq(self):
        return [joint.dq for joint in self.joints]

    @property
    def tau(self):
        return [joint.tau for joint in self.joints]

    @property
    def fault_axes(self):
        return []

    @property
    def drop_hold_inferred(self):
        return False

    @property
    def fault_detail_available(self):
        return False

    @property
    def faulted(self):
        return self.mode == 6

    @property
    def fault_detail(self):
        return "estop" if self.faulted else ""


class Msg:
    def __init__(self, value):
        self.value = value
        self.hz = 0.0
        self.timestamp = time.time()


_QMIN = [-2.809547, -1.727547, -2.809547, -3.071547,
         -2.809547, -1.553547, -1.553547]
_QMAX = [2.809547, 1.727547, 2.809547, 0.017547,
         2.809547, 1.553547, 1.553547]
#: 物理硬限位（自动标零撞挡用）：软限位放宽后仍不能越过。
_HARD_MIN = [-2.827433, -1.745329, -2.827433, -3.089233,
             -2.827433, -1.570796, -1.570796]
_HARD_MAX = [2.827433, 1.745329, 2.827433, 0.034907,
             2.827433, 1.570796, 1.570796]


class JointParam:
    def __init__(self, idx, kp=60.0, kd=2.0, tau_max=10.0,
                 q_min=None, q_max=None):
        self.idx = idx
        self.kp = kp
        self.kd = kd
        self.tau_max = tau_max
        self.q_min = _QMIN[idx] if q_min is None else q_min
        self.q_max = _QMAX[idx] if q_max is None else q_max


class _Params:
    """假参数区：软限位可读写，用于自动标零的放宽/恢复路径。"""

    def __init__(self, arm):
        self._arm = arm

    def all_joint_params(self):
        return [JointParam(index,
                           q_min=self._arm._limits[0][index],
                           q_max=self._arm._limits[1][index])
                for index in range(7)]

    def get_joint_param(self, idx, timeout=1.0):
        return Msg(JointParam(idx,
                              q_min=self._arm._limits[0][idx],
                              q_max=self._arm._limits[1][idx]))

    def set_joint_limits(self, idx, q_min, q_max):
        self._arm._limits[0][idx] = float(q_min)
        self._arm._limits[1][idx] = float(q_max)


class LicenseInfo:
    state = 1
    ver = 1
    uid = bytes.fromhex("00112233445566778899aabb")
    cust_id = 1042
    issued = 20260920
    flags = 0

    @property
    def activated(self):
        return self.state != 0

    @property
    def state_name(self):
        return "activated"

    @property
    def uid_hex(self):
        return self.uid.hex()


class _ZeroG:
    def __init__(self, arm):
        self.arm = arm

    def __enter__(self):
        self.arm.zero_g_active_flag = True
        return self.arm

    def __exit__(self, *exc):
        self.arm.zero_g_active_flag = False
        return False


class Arm:
    n = 7
    firmware = "Litearm1.14.2-7J"

    def __init__(self, port=None, **kwargs):
        self.port = port
        self._q = [0.0] * 7
        self._dq = [0.0] * 7
        self._enabled = False
        self._mode = 0
        self._limits = (list(_QMIN), list(_QMAX))
        self.zero_g_active_flag = False
        #: 0x26 前馈/补偿向量（7=gravity_scale，16=drag_gain）
        self._ff = {7: [1.0] * 7, 16: [0.6] * 7}

    # ── 生命周期 ────────────────────────────────────────────────────────────
    def connect(self, port=None):
        self._mode = 1
        return self

    def close(self):
        self._enabled = False

    def enable(self, attempts=12):
        self._enabled = True
        self._mode = 1

    def disable(self):
        self._enabled = False

    def emergency_stop(self):
        if _fails("estop_nolatch"):
            return
        self._enabled = False
        self._mode = 6
        self._dq = [0.0] * 7

    def reset(self):
        self._mode = 1 if self._enabled else 0

    def clear_faults(self):
        self._mode = 1 if self._enabled else 0

    def park(self):
        return None

    # ── 动作 ────────────────────────────────────────────────────────────────
    def home(self, timeout=None):
        self._q = [0.0] * 7
        self._dq = [0.0] * 7
        return self.get_status_now().value

    def movej(self, q, speed=1.0):
        self._q = [max(_QMIN[i], min(_QMAX[i], float(v)))
                   for i, v in enumerate(q)]
        self._dq = [0.2] * 7
        timer = threading.Timer(1.0, self._settle)
        timer.daemon = True
        timer.start()
        return self.get_status_now().value

    def _settle(self):
        if self._mode != 6:
            self._dq = [0.0] * 7

    def zero_g(self, period=0.1):
        return _ZeroG(self)

    # ── 读取 ────────────────────────────────────────────────────────────────
    def get_status_now(self, timeout=0.5):
        return Msg(RobotState(self._q, self._dq, self._enabled, self._mode))

    def get_state(self, refresh=False, **kwargs):
        return self.get_status_now()

    def move_js(self, q, dq=None, tau_ff=None):
        self._q = [max(self._limits[0][i], min(self._limits[1][i], float(v)))
                   for i, v in enumerate(q)]

    def send_mit_all(self, q, dq, kp, kd, tau):
        """假 MIT：目标立即跟到（软限位内，且撞物理硬限位后停住）。"""
        self._q = [
            max(_HARD_MIN[i], min(_HARD_MAX[i],
                                 max(self._limits[0][i],
                                     min(self._limits[1][i], float(v)))))
            for i, v in enumerate(q)]
        self._dq = [0.0] * 7

    def motor_zero(self, axes=None, timeout=None):
        for axis in (axes or range(7)):
            self._q[int(axis)] = 0.0
        self._mode = 0
        return Msg(RobotState(self._q, self._dq, self._enabled, self._mode))

    def get_tcp(self, timeout=0.6):
        return Msg((self._q[0] * 100.0, self._q[1] * 100.0,
                    self._q[2] * 100.0, 0.0, 0.0, 0.0))

    # ── 0x26 前馈/补偿向量 ──────────────────────────────────────────────────
    def get_ff_vec(self, item, timeout=1.0):
        return Msg(list(self._ff.get(int(item), [0.0] * 7)))

    def set_ff_vec(self, item, values):
        if len(values) != 7:
            raise ValueError("set_ff_vec 需 7 值")
        self._ff[int(item)] = [float(v) for v in values]

    def license(self, timeout=1.0):
        return LicenseInfo()

    @property
    def params(self):
        return _Params(self)
