English | [简体中文](port-map.zh-CN.md)

This document maps the production-host scripts (`上位机测试项脚本/产线上位机`) to test items in this framework.

# Port map

## Full-arm tests (9/9 ported)

| Source script | Item here | Status | Notes |
| --- | --- | --- | --- |
| `01_CAN复测.py` | `items/arm/015_can_retest.py` | ✅ | 7 axes present / frame refresh / faults; default 300 s |
| `02_回零.py` | `items/arm/020_home.py` | ✅ | SDK `home()`, per-axis deviation |
| `03_软件急停与复位.py` | `items/arm/030_estop.py` | ✅ | E-stop during J1 motion; latch / tail speed / restore |
| `04_方向检查.py` | `items/arm/040_direction.py` | ✅ upgraded | Per-joint jog + crosstalk; optional end-effector IMU axis check and install calibration |
| `05_零重力拖拽漂移.py` | `items/arm/050_zero_g.py` | ✅ upgraded | Per pose: movej → zero gravity → hold 3 s → measure each joint change; auto-tunes per-joint compensation (60% start, ±10% per round, max 3) and rejects the arm if it still fails |
| `06_关节满行程.py` | `items/arm/065_joint_range.py` | ✅ | Replays `assets/trajectories/joint_range/`; follow/overshoot/hold jitter |
| `07_重复定位精度.py` | `items/arm/060_repeat.py` | ⚠ different metric | TCP spread instead of the dial-gauge readings |
| `08_空载老化.py` | `items/arm/070_aging.py` | ✅ | Replays `traj_aging_all.csv`; temperature/faults; homes at the end |
| `09_软限位截断.py` | `items/arm/080_soft_limit.py` | ✅ | Reads J1/J4 limits from firmware, drives past them, verifies clamping |

Criteria come from the old `criteria.py` and the parameter names in each script's
`main()`; trajectories come from `new_arm_joint_range_20261014`.

## Additional scripts (2026-12-02)

Two standalone test scripts were ported as arm items:

| Source script | Here | Status | Notes |
| --- | --- | --- | --- |
| `04_方向检查.py` | `items/arm/040_direction.py` + `items/arm/040_direction.py`（自包含） | ✅ | Encoder criteria plus optional WT9011DCL IMU axis check; built-in mount, `imu_calibrate` re-runs calibration |
| `06_SDK自动标零.py` | `items/arm/090_motor_zero.py` | ✅ | 0x23 widen, 100 Hz MIT seek, q_zero, 0x0C write, limit restore, re-enable |

The activation, erase, flash and identification scripts are **not** part of this
bench; it is a test host only.

## Pretest / motor / end effector (not ported yet)

| Source script | Depends on | Status |
| --- | --- | --- |
| `前置测试.py` | Raw USB-CAN, **STM32 unplugged**; CAN stability / zero (0xFE+0xAA) / parameter write-back | Pending |
| `电机测试.py` | Raw USB-CAN; identity gate / parameter sync / screening | Pending |
| `电机标ID.py` | Raw USB-CAN; write MST_ID/ESC_ID + save flash + read-back | Pending (flash write is irreversible) |
| `末端测试.py` | Raw USB-CAN; detect gripper/hand, SN, cycles | Partial: cycle items exist; detection/SN pending |

These depend on `litegrip.can` raw registers and flash writes, and need the STM32
unplugged (pretest/motor) or an end effector attached. This bench currently has the
full arm only, so the full-arm nine are delivered first.

## Deliberate differences

- **Repeatability**: the source uses dial-gauge readings; here it is the TCP spread
  with a 0.5 mm limit. A dial-gauge item can be added if that exact method is required.
- **Zero gravity**: fixed poses (`zero_g_poses`): movej to each pose, enter zero gravity, hold 3 s, measure each joint change; no operator dragging. When a point fails, the item stops, finds the worst joint and the drift direction (up/down from the flange z), and tunes that joint's compensation by 10 points (60% start) for up to 3 rounds. If it still fails, the item fails with a return/rework verdict. The tuned value is RAM-only and restored afterwards.
- **Direction**: the source jogs 30° by default; here 17.2° (`arm.step_rad:
  0.30` in `hardware.yaml`). Raise it to 0.5 for a 30° stroke. When
  `imu.enabled` is true, both the encoder and IMU criteria must pass. IMU is
  off by default (source enables it by default); calibration returns to the
  pre-calibration pose instead of leaving the arm at the calibration pose.
- **E-stop**: the motor-feedback criteria are ported; the manual "no coasting" check
  is still recommended on the floor.
