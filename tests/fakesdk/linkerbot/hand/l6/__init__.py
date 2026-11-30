# -*- coding: utf-8 -*-
"""测试用假 LinkerHand L6 —— 角度快照与下发，不碰 CAN。"""
from __future__ import annotations

import os


def _fails(name: str) -> bool:
    return name in os.environ.get("FAKESDK_FAIL", "").split(",")


class _Angles:
    def __init__(self, values):
        self._values = [float(v) for v in values]

    def to_list(self):
        return list(self._values)


class _Snapshot:
    def __init__(self, values):
        self.angles = _Angles(values)


class _AngleAPI:
    def __init__(self):
        self._values = [0.0] * 6

    def set_angles(self, values):
        if _fails("hand_stuck"):
            return
        self._values = [float(v) for v in values]

    def get_snapshot(self):
        return _Snapshot(self._values)


class L6:
    def __init__(self, side="left", interface_name="can0", **kwargs):
        self.side = side
        self.interface_name = interface_name
        self.angle = _AngleAPI()

    def close(self):
        return None
