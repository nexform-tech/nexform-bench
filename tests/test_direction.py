# -*- coding: utf-8 -*-
"""方向检查纯判据：单步规划与编码器分类。"""
from __future__ import annotations

import importlib.util
import math
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ITEM = REPO / "items" / "arm" / "040_direction.py"


def _load():
    spec = importlib.util.spec_from_file_location("direction_item", ITEM)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dc = _load()


def test_plan_step_prefers_positive_direction():
    q0 = [0.0] * 7
    target, delta = dc.plan_step(0, q0, 0.05, dc.FW_QMIN, dc.FW_QMAX)
    assert delta == 0.05
    assert target[0] == 0.05
    assert target[1:] == q0[1:]


def test_plan_step_flips_near_upper_limit():
    q0 = [float(dc.FW_QMAX[0]) - 0.02] + [0.0] * 6
    target, delta = dc.plan_step(0, q0, 0.05, dc.FW_QMIN, dc.FW_QMAX)
    assert delta < 0
    assert target[0] < q0[0]


def test_plan_step_skips_when_no_room():
    q0 = [0.0] * 7
    q_min = list(dc.FW_QMIN)
    q_max = list(dc.FW_QMAX)
    q_min[0] = -0.004
    q_max[0] = 0.004
    target, delta = dc.plan_step(0, q0, 0.05, q_min, q_max)
    assert delta == 0.0
    assert target[0] == q0[0]


def test_classify_pass_and_crosstalk():
    dq = [0.05, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    verdict = dc.classify(0, 0.05, dq, crosstalk_tol_rad=math.radians(1.0))
    assert verdict.status == dc.STATUS_PASS
    assert verdict.crosstalk_deg == 0.0

    dq[2] = math.radians(2.0)
    verdict = dc.classify(0, 0.05, dq, crosstalk_tol_rad=math.radians(1.0))
    assert verdict.status == dc.STATUS_CROSSTALK
    assert verdict.crosstalk_joint == 2


def test_classify_reversed_and_no_move():
    dq = [-0.05] + [0.0] * 6
    verdict = dc.classify(0, 0.05, dq, crosstalk_tol_rad=math.radians(1.0))
    assert verdict.status == dc.STATUS_REVERSED

    verdict = dc.classify(0, 0.05, [0.001] + [0.0] * 6,
                          crosstalk_tol_rad=math.radians(1.0))
    assert verdict.status == dc.STATUS_NO_MOVE
