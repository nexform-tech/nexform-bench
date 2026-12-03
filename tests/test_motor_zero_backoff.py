# -*- coding: utf-8 -*-
"""arm.motor_zero 的单侧退让角：J4 默认 4°，其它轴 2°，判据可覆盖（issue #10）。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ITEM_PATH = REPO / "items" / "arm" / "090_motor_zero.py"


def _load():
    spec = importlib.util.spec_from_file_location("motor_zero_item", ITEM_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_j4_default_backoff_is_four_degrees():
    module = _load()
    criteria = dict(module.ITEM["criteria"])
    assert module._backoff_deg(4, criteria) == 4.0


def test_other_axes_keep_two_degrees():
    module = _load()
    criteria = dict(module.ITEM["criteria"])
    for axis in (1, 2, 3, 5, 6, 7):
        assert module._backoff_deg(axis, criteria) == 2.0


def test_criteria_can_override_per_axis():
    module = _load()
    criteria = dict(module.ITEM["criteria"])
    criteria["j4_backoff_deg"] = 5.0
    assert module._backoff_deg(4, criteria) == 5.0
    criteria["backoff_deg"] = 3.0
    assert module._backoff_deg(1, criteria) == 3.0
    # J4 有自己的默认，全局 backoff_deg 不覆盖它
    assert module._backoff_deg(4, criteria) == 5.0


def test_global_backoff_deg_does_not_override_j4_default():
    module = _load()
    criteria = dict(module.ITEM["criteria"])
    criteria["backoff_deg"] = 3.0
    assert module._backoff_deg(4, criteria) == 4.0
