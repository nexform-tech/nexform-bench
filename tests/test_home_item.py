# -*- coding: utf-8 -*-
"""回零测试项：限内走 movej、限外退回固件 home() 的判据。"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[1]
ITEM = REPO / "items" / "arm" / "020_home.py"


def _module():
    spec = importlib.util.spec_from_file_location("home_item", ITEM)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_inside_soft_limits():
    home = _module()
    q_min = [-1.0] * 7
    q_max = [1.0] * 7
    assert home._inside([0.0] * 7, q_min, q_max)
    assert home._inside([1.0] + [0.0] * 6, q_min, q_max)
    assert not home._inside([1.01] + [0.0] * 6, q_min, q_max)
    assert not home._inside([0.0] * 6 + [-1.5], q_min, q_max)


def test_soft_limits_fall_back_to_firmware_constants():
    home = _module()
    sys.path.insert(0, str(REPO / "items"))
    try:
        from _common import direction
        arm = SimpleNamespace(params=SimpleNamespace(
            get_joint_param=lambda _i: (_ for _ in ()).throw(RuntimeError)))
        q_min, q_max = home._soft_limits(arm, 7)
        assert q_min == [float(v) for v in direction.FW_QMIN]
        assert q_max == [float(v) for v in direction.FW_QMAX]
    finally:
        sys.path.pop(0)
