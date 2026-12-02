# -*- coding: utf-8 -*-
"""测试用假 litegrip —— 覆盖测试项用到的动作链，不碰 CAN。"""
from __future__ import annotations

import os


def _fails(name: str) -> bool:
    return name in os.environ.get("FAKESDK_FAIL", "").split(",")


class GripperConfig:
    def __init__(self):
        self.calibrated = True
        self.pos_closed_rad = 0.0
        self.pos_open_rad = 1.14
        self.rad_to_mm = 105.26
        self.max_stroke_mm = 120.0


class GripperState:
    def __init__(self, position_mm=0.0, torque_nm=0.0):
        self.position_mm = float(position_mm)
        self.torque_nm = float(torque_nm)
        self.position_rad = 0.0
        self.error_code = 1
        self.fresh = True


class MoveResult:
    def __init__(self, ok, position_mm):
        self.ok = bool(ok)
        self.reached = bool(ok)
        self.stalled = False
        self.protected = False
        self.state = GripperState(position_mm)

    def __bool__(self):
        return self.ok


class EnableResult:
    def __init__(self, ok=True, tries=1):
        self.ok = bool(ok)
        self.tries = int(tries)


class LiteGrip:
    def __init__(self, channel="can0", can_id=8, **kwargs):
        self.channel = channel
        self.can_id = int(can_id)
        self.config = GripperConfig()
        self._enabled = False
        self._position_mm = 0.0

    def connect(self):
        return True

    def load_calibration(self, path=None):
        self.config.calibrated = True
        return True

    def save_calibration(self, path=None):
        return str(path or "/tmp/fake-calibration.json")

    def enable(self, retries=None):
        self._enabled = True
        return EnableResult(True)

    def disable(self):
        self._enabled = False

    def stop(self):
        return None

    def disconnect(self):
        self._enabled = False

    def is_enabled(self):
        return self._enabled

    def goto(self, position_mm, kp=None, kd=None, duration=0.5):
        self._position_mm = float(position_mm)
        return MoveResult(True, self._position_mm)

    def close(self, speed=None, **kwargs):
        if _fails("gripper_close"):
            return MoveResult(False, 50.0)
        self._position_mm = 5.0
        return MoveResult(True, self._position_mm)

    def open(self, speed=None, **kwargs):
        self._position_mm = 85.0
        return MoveResult(True, self._position_mm)
