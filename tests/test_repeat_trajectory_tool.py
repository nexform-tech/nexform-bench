# -*- coding: utf-8 -*-
"""重复定位的薄适配层测试；录制/回放引擎来自 litearm-tool-trajectory。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
TOOL_SRC = REPO / "sdk" / "litearm-tool-trajectory" / "src"
if str(TOOL_SRC) not in sys.path:
    sys.path.insert(0, str(TOOL_SRC))

import litearm_tool_trajectory as tool  # noqa: E402

from _common import trajectory_tool as tt  # noqa: E402


def _q(value, n=7):
    return tuple([float(value)] * n)


def _trajectory(rows):
    return tool.Trajectory(
        samples=[tool.Sample(t=t, q=q, dq=dq) for t, q, dq in rows],
        n_joints=7,
        source="test",
        rate_hz=100.0,
    )


def test_vendored_tool_has_recording_and_playback_api():
    assert tool.__version__ == "0.1.0"
    assert callable(tool.record)
    assert callable(tool.play)


def test_window_takes_last_stable_seconds():
    traj = _trajectory([
        (0.0, _q(0.0), _q(1.0)),
        (0.1, _q(0.1), _q(1.0)),
        (0.2, _q(0.2), _q(0.0)),
        (0.3, _q(0.21), _q(0.0)),
        (0.4, _q(0.20), _q(0.0)),
    ])
    start, mean, peak, count = tt.window(traj, 0.2)
    assert start == pytest.approx(0.2)
    assert count == 3
    assert mean[0] == pytest.approx((0.2 + 0.21 + 0.20) / 3)
    assert peak == pytest.approx(0.01)


def test_window_handles_short_trajectory():
    traj = _trajectory([(0.0, _q(0.0), _q(0.0))])
    # 窗口跨度大于轨迹时仍取全部样本。
    start, _mean, _peak, count = tt.window(traj, 3.0)
    assert start == 0.0 and count == 1


def test_approach_and_reverse_are_mirrors():
    traj = _trajectory([
        (0.0, _q(0.0), _q(0.0)),
        (0.1, _q(0.1), _q(1.0)),
        (0.2, _q(0.2), _q(0.0)),
        (0.3, _q(0.21), _q(0.0)),
    ])
    start, contact, _peak, _count = tt.window(traj, 0.1)
    approach = tt.approach(tool, traj, start, contact)
    assert approach.samples[-1].q == contact
    assert approach.samples[-1].t == pytest.approx(start)
    assert approach.duration == pytest.approx(start)

    reverse = tt.reverse(tool, approach)
    assert reverse.samples[0].q == contact
    assert reverse.samples[-1].q == approach.samples[0].q
    assert reverse.samples[0].t == 0.0
    assert reverse.samples[-1].t == pytest.approx(approach.duration)
    assert reverse.samples[0].dq[0] == pytest.approx(-approach.samples[-1].dq[0])


def test_approach_rejects_empty():
    traj = _trajectory([(0.0, _q(0.0), _q(0.0))])
    with pytest.raises(ValueError, match="录制过短"):
        tt.approach(tool, traj, 0.0, _q(0.0))


def test_hold_trajectory_is_one_sample():
    hold = tt.hold(tool, _q(0.3), 7, rate_hz=100.0)
    assert len(hold.samples) == 1
    assert hold.samples[0].q == _q(0.3)
    assert hold.duration == 0.0


def test_joint_span_and_dq_peak():
    samples = [tool.Sample(t=0.0, q=_q(0.0), dq=(0.5,) * 7),
               tool.Sample(t=0.1, q=_q(0.2), dq=(-1.5,) * 7)]
    assert tt.joint_span(samples) == pytest.approx(0.2)
    assert tt.max_abs_dq(samples) == pytest.approx(1.5)


def test_limits_violation_flags_axis():
    class Param:
        def __init__(self, lo, hi):
            self.q_min = lo
            self.q_max = hi

    params = [Param(-1.0, 1.0)] * 7
    inside = [tool.Sample(t=0.0, q=_q(0.5), dq=(0.0,) * 7)]
    assert tt.limits_violation(params, inside) == []
    outside = [tool.Sample(t=0.0, q=_q(1.5), dq=(0.0,) * 7)]
    bad = tt.limits_violation(params, outside)
    assert len(bad) == 7
    assert bad[0].startswith("J1")


def test_spread_mm():
    assert tt.spread_mm([0.01, -0.02, 0.03]) == pytest.approx(0.05)
    assert tt.spread_mm([]) == 0.0
