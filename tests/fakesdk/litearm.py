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
            # DM 状态字：1 = 使能正常，0 = 未使能。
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


class _ModelStatus:
    def __init__(self, dirty: bool, staged_mask: int = 0):
        self.override = 1
        self.staged_mask = int(staged_mask)
        self.dirty = int(bool(dirty))


class _Model:
    def __init__(self, arm):
        self._arm = arm

    def probe(self):
        return True

    def status(self, timeout=1.0):
        return Msg(_ModelStatus(self._arm._dirty, self._arm._staged_mask))

    def set_body(self, idx, vals):
        idx = int(idx)
        if len(vals) != 10:
            raise ValueError("body 需 10 值")
        self._arm._staging_body[idx] = [float(v) for v in vals]
        self._arm._staged_mask |= 1 << idx

    def get_body(self, idx, timeout=1.0):
        return Msg(list(self._arm._model_body[int(idx)]))

    def set_jm(self, vals):
        if len(vals) != 7:
            raise ValueError("jm 需 7 值")
        self._arm._staging_jm = [float(v) for v in vals]
        self._arm._staged_mask |= 1 << 9

    def get_jm(self, timeout=1.0):
        return Msg(list(self._arm._model_jm))

    def commit(self, mask):
        for idx, vals in self._arm._staging_body.items():
            self._arm._model_body[idx] = list(vals)
        if self._arm._staging_jm is not None:
            self._arm._model_jm = list(self._arm._staging_jm)
        self._arm._staging_body.clear()
        self._arm._staging_jm = None
        self._arm._staged_mask = 0
        self._arm._dirty = True


_QMIN = [-2.809547, -1.727547, -2.809547, -3.071547,
         -2.809547, -1.553547, -1.553547]
_QMAX = [2.809547, 1.727547, 2.809547, 0.017547,
         2.809547, 1.553547, 1.553547]
#: 物理硬限位：软限位放宽后仍不能越过。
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


class JointMotion:
    """假 `RSP_JOINT_MOTION`：默认给足够高的 vel_max，不让封顶拖慢用例。

    `FAKESDK_VEL_MAX` 可调低，用于验证"按固件 vel_max 封顶"的日志与行为。
    """

    def __init__(self, idx, vel_max=None):
        if vel_max is None:
            vel_max = float(os.environ.get("FAKESDK_VEL_MAX", "1000"))
        self.idx = idx
        self.speed_limit = vel_max
        self.vel_max = vel_max
        self.acc_max = 1000.0
        self.jerk = 10000.0


class _Params:
    """假参数区：软限位可读写。"""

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

    def get_joint_motion(self, idx, timeout=1.0):
        return Msg(JointMotion(idx))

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
        # 只在前 0.8 s 模拟"人手拖动"，之后稳定 —— 否则 3 s 稳定窗口
        # 会看到一条永远在动的假轨迹。
        self.arm._drag_until = time.monotonic() + 0.8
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
        self._dirty = False
        self._model_body = [[0.0] * 10 for _ in range(9)]
        self._model_jm = [0.0] * 7
        self._staging_body = {}
        self._staging_jm = None
        self._staged_mask = 0
        self._ff_vec = {}
        self.payload = None
        self.zero_g_active_flag = False
        self._drag_until = 0.0

    @property
    def model(self):
        return _Model(self)

    def set_ff_vec(self, item, values):
        if len(values) != 7:
            raise ValueError("需 7 值")
        self._ff_vec[int(item)] = [float(v) for v in values]

    def set_payload(self, mass, com=(0.0, 0.0, 0.0)):
        self.payload = (float(mass), tuple(float(v) for v in com))

    def get_ff_vec(self, item, timeout=1.0):
        return Msg(list(self._ff_vec.get(int(item), [0.0] * 7)))

    def get_ff_scalar(self, item, sub=0, timeout=1.0):
        # 0x28 item6 = gravity 向量；假臂默认正装，FAKESDK_GRAVITY 可覆盖。
        if int(item) == 6:
            raw = os.environ.get("FAKESDK_GRAVITY", "0,0,-9.81")
            return Msg([float(v) for v in raw.split(",")][int(sub)])
        return Msg(0.0)

    def save_params(self):
        if self._enabled:
            raise RuntimeError("ERR{0x25,0x04}: 固化需先失能")
        self._dirty = False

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

    def movej_sync(self, q, speed=1.0):
        return self.movej(q, speed=speed)

    def joint_follow(self, q, dq, kp, kd):
        """假 joint-follow：目标立即跟到（软限位内）。"""
        self._q = [max(self._limits[0][i],
                       min(self._limits[1][i], float(v)))
                   for i, v in enumerate(q)]
        self._dq = [float(v) for v in dq]

    def _settle(self):
        if self._mode != 6:
            self._dq = [0.0] * 7

    def zero_g(self, period=0.1):
        return _ZeroG(self)

    # ── 读取 ────────────────────────────────────────────────────────────────
    def get_status_now(self, timeout=0.5):
        return Msg(RobotState(self._q, self._dq, self._enabled, self._mode))

    def get_state(self, refresh=False, **kwargs):
        # 零重力拖动仿真：每次读缓存前进一点点，让"录制 → 回放"全流程在
        # 假 SDK 下也能得到非零轨迹。只影响 zero_g 激活期间；其它测试项
        # 不读这个窗口，050 的判据在 fixture 里已放宽。
        if (self.zero_g_active_flag
                and os.environ.get("FAKESDK_DRAG", "1") != "0"
                and time.monotonic() < self._drag_until):
            self._q = [min(self._limits[1][i],
                           max(self._limits[0][i], value + 0.0025))
                       for i, value in enumerate(self._q)]
            self._dq = [0.125] * 7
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

    def get_tcp(self, timeout=0.6):
        return Msg((self._q[0] * 100.0, self._q[1] * 100.0,
                    self._q[2] * 100.0, 0.0, 0.0, 0.0))

    def ik(self, pose, q_seed=None, timeout=3.0):
        """假 IK：直接返回种子（预接近点与目标同一构型，够跑通流程）。"""
        if q_seed is None:
            return [0.0] * 7
        return [float(v) for v in q_seed]

    def license(self, timeout=1.0):
        return LicenseInfo()

    @property
    def params(self):
        return _Params(self)
