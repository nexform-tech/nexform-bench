# -*- coding: utf-8 -*-
"""IMU 数学：四元数差分、正运动学、安装标定与方向判定（纯函数）。"""
from __future__ import annotations

import importlib.util
import math
from pathlib import Path

import numpy as np
import pytest

REPO = Path(__file__).resolve().parents[1]
ITEM = REPO / "items" / "arm" / "040_direction.py"


def _load():
    spec = importlib.util.spec_from_file_location("direction_item", ITEM)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


imu = _load()


def _rot_axis(axis, angle):
    axis = np.asarray(axis, float)
    axis = axis / np.linalg.norm(axis)
    k = np.array([[0, -axis[2], axis[1]],
                  [axis[2], 0, -axis[0]],
                  [-axis[1], axis[0], 0]], float)
    return np.eye(3) + math.sin(angle) * k + (1 - math.cos(angle)) * (k @ k)


def _quat_from_rotvec(vec):
    vec = np.asarray(vec, float)
    angle = float(np.linalg.norm(vec))
    if angle < 1e-12:
        return np.array([1.0, 0.0, 0.0, 0.0])
    axis = vec / angle
    half = angle / 2.0
    return np.array([math.cos(half), *(math.sin(half) * axis)])


def _snapshot(quat, accel=(0.0, 0.0, 1.0)):
    return imu.ImuSnapshot(
        quat=np.asarray(quat, float),
        accel_g=np.asarray(accel, float),
        gyro_dps=np.zeros(3),
        t=0.0)


def test_delta_rotvec_round_trip():
    q0 = np.array([1.0, 0.0, 0.0, 0.0])
    rot = np.array([0.02, -0.03, 0.05])
    q1 = _quat_from_rotvec(rot)
    assert np.allclose(imu.delta_rotvec(q0, q1), rot, atol=1e-9)


def test_fk_frames_axes_are_unit_and_orthonormal():
    q = [0.1, 0.2, -0.3, 0.4, -0.2, 0.3, -0.1]
    axes, rotation = imu.fk_frames(q)
    assert axes.shape == (7, 3)
    assert np.allclose(np.linalg.norm(axes, axis=1), 1.0, atol=1e-12)
    assert np.allclose(rotation @ rotation.T, np.eye(3), atol=1e-12)
    assert np.linalg.det(rotation) == pytest.approx(1.0)


def _synthetic_calibration():
    q_ref = [0.1, 0.2, -0.3, 0.4, -0.2, 0.3, -0.1]
    axes, r_flange = imu.fk_frames(q_ref)
    r_fs = _rot_axis([0.2, -0.4, 0.9], 0.35)
    steps = [0.3, -0.25, 0.2, -0.15, 0.25, -0.2, 0.15]
    recs = {}
    for index in range(7):
        w = (r_fs.T @ r_flange.T) @ axes[index] * steps[index]
        recs[index] = {
            "step_rad": steps[index],
            "q_before": list(q_ref),
            "snap_before": _snapshot([1, 0, 0, 0]),
            "snap_after": _snapshot([1, 0, 0, 0]),
            "w_quat": w,
        }
    return q_ref, axes, r_flange, r_fs, steps, recs


def test_calibrate_recovers_mount_rotation():
    _q, _axes, _r_flange, r_fs, _steps, recs = _synthetic_calibration()
    cal = imu.calibrate(recs)
    assert cal["ok"], cal
    assert cal["convention"] == 1
    assert cal["signs"] == [1] * 7
    assert np.allclose(np.asarray(cal["R_flange_sensor"]), r_fs, atol=1e-9)
    assert cal["gap"] > imu.MIN_SOLVE_GAP


def test_calibrate_needs_three_steps():
    _q, _axes, _r_flange, _r_fs, _steps, recs = _synthetic_calibration()
    cal = imu.calibrate({0: recs[0], 1: recs[1]})
    assert not cal["ok"]
    assert "至少需要 3 个" in cal["error"]


def test_imu_verdict_accepts_expected_axis_and_rejects_reverse():
    q_ref, axes, r_flange, r_fs, steps, _recs = _synthetic_calibration()
    mount = {"R_flange_sensor": r_fs, "convention": 1}
    for index in range(7):
        expected = (r_fs.T @ r_flange.T) @ axes[index] * steps[index]
        before = _snapshot([1, 0, 0, 0])
        after = _snapshot(_quat_from_rotvec(expected))
        verdict = imu.imu_verdict(mount, q_ref, steps[index], index,
                                  before, after)
        assert verdict["ok"], (index, verdict)
        assert verdict["sign"] == 1
        assert verdict["axis_err_deg"] < 0.01

        reverse = imu.imu_verdict(
            mount, q_ref, steps[index], index, before,
            _snapshot(_quat_from_rotvec(-expected)))
        assert not reverse["ok"]
        assert reverse["sign"] == -1


def test_load_mount_falls_back_to_builtin(tmp_path):
    mount = imu.load_mount(tmp_path / "missing.json")
    assert mount["source"] == "builtin"
    assert np.asarray(mount["R_flange_sensor"]).shape == (3, 3)
    assert mount["gap"] > imu.MIN_SOLVE_GAP


def test_save_mount_round_trip(tmp_path):
    _q, _axes, _r_flange, r_fs, _steps, recs = _synthetic_calibration()
    cal = imu.calibrate(recs)
    path = tmp_path / "imu_mount.json"
    imu.save_mount(path, R_flange_sensor=cal["R_flange_sensor"],
                   convention=cal["convention"], cal_q_deg=cal["cal_q_deg"],
                   residual_rad=cal["residual_rad"],
                   second_best_rad=cal["second_best_rad"],
                   signs=cal["signs"], per_joint=cal["per_joint"])
    loaded = imu.load_mount(path)
    assert loaded["source"] == str(path)
    assert np.allclose(loaded["R_flange_sensor"], r_fs, atol=1e-9)


def test_parse_cal_q():
    assert len(imu.parse_cal_q("0,15,15,-15,15,10,15")) == 7
    with pytest.raises(ValueError):
        imu.parse_cal_q("1,2,3")
