# -*- coding: utf-8 -*-
"""测试用假 litegrip.can —— 单电机快筛的完整逻辑用。"""
from __future__ import annotations

import os
from enum import IntEnum


def _fails(name: str) -> bool:
    return name in os.environ.get("FAKESDK_FAIL", "").split(",")


class MotorType(IntEnum):
    DM3507 = 0
    DM4310 = 1
    DM4340 = 3
    DM6006 = 5
    DM6248P = 6


class MotorState:
    def __init__(self, can_id):
        self._can_id = int(can_id)
        self._mst_id = int(can_id) + 0x10
        self.motor_type = MotorType.DM4310
        self.position = 0.0
        self.velocity = 0.0
        self.torque = 0.0
        self.error = 0
        self.t_mos = 30
        self.t_coil = 30
        self.last_update = 0.0

    @property
    def can_id(self):
        return self._can_id

    @property
    def mst_id(self):
        return self._mst_id


class CanTransport:
    def __init__(self, channel, mode=None):
        self.channel = channel
        self._open = False

    def open(self):
        self._open = True

    def close(self):
        self._open = False

    def is_open(self):
        return self._open


class MotorController:
    def __init__(self, transport):
        self.transport = transport
        self.motor = None

    def add_motor(self, can_id, mst_id=None, motor_type=MotorType.DM4310,
                  control_mode=None):
        self.motor = MotorState(can_id)
        self.motor.motor_type = motor_type
        return self.motor

    def poll(self, timeout_s=0.0):
        return self.motor

    def enable(self, motor):
        return None

    def disable(self, motor):
        return None

    def control_mit(self, motor, kp, kd, q, dq=0.0, tau=0.0):
        if _fails("motor_stuck"):
            return
        motor.position = float(q)

    def close(self):
        self.transport.close()
