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
| `05_零重力拖拽漂移.py` | `items/arm/050_zero_g.py` | ✅ | Per pose: movej → zero gravity → hold 3 s → measure each joint change; poses in `zero_g_poses` |
| `06_关节满行程.py` | `items/arm/065_joint_range.py` | ✅ | Replays `assets/trajectories/joint_range/`; follow/overshoot/hold jitter |
| `07_重复定位精度.py` | `items/arm/060_repeat.py` | ✅ pending HW | Zero-G teach record → zero the dial → replay the taught path N rounds |
| `08_空载老化.py` | `items/arm/070_aging.py` | ✅ | Replays `traj_aging_all.csv`; temperature/faults; homes at the end |
| `09_软限位截断.py` | `items/arm/080_soft_limit.py` | ✅ | Reads J1/J4 limits from firmware, drives past them, verifies clamping |

Criteria come from the old `criteria.py` and the parameter names in each script's
`main()`; trajectories come from `new_arm_joint_range_20261014`.

## Additional scripts (2026-12-02)

The direction-check script was ported as an arm item:

| Source script | Here | Status | Notes |
| --- | --- | --- | --- |
| `04_方向检查.py` | `items/arm/040_direction.py`（自包含） | ✅ | Encoder criteria plus optional WT9011DCL IMU axis check; built-in mount, `imu_calibrate` re-runs calibration |

Flashing and automatic zeroing are **not** part of this bench. Activation and
license erase are run lifecycle hooks: `tools/activation/activate.py` writes
`0x3F` before the first item, and `erase_license.py` enters DFU to erase
sector 6 after the last item (also on stop/e-stop).

## Pretest / motor (not ported yet)

| Source script | Depends on | Status |
| --- | --- | --- |
| `前置测试.py` | Raw USB-CAN, **STM32 unplugged**; CAN stability / zero (0xFE+0xAA) / parameter write-back | Pending |
| `电机测试.py` | Raw USB-CAN; identity gate / parameter sync / screening | Pending |
| `电机标ID.py` | Raw USB-CAN; write MST_ID/ESC_ID + save flash + read-back | Pending (flash write is irreversible) |

These depend on raw USB-CAN and flash writes, and need the STM32 unplugged. This
bench tests the full arm only, so they are out of scope.

## Deliberate differences

- **Repeatability**: recording and playback use `litearm-tool-trajectory`
  (zero-G recording + `joint_follow` streaming); this item adds per-round
  dial-gauge readings and the reverse return. Each round approaches the
  measurement point forward, holds for the reading, then returns along the same
  path in reverse. The criterion is the range of N readings (default 5) ≤ 0.5 mm.
- **Zero gravity**: fixed poses (`zero_g_poses`): movej to each pose, enter zero gravity, hold 3 s, measure each joint change; no operator dragging.
- **Direction**: the source jogs 30° by default; here 17.2° (`arm.step_rad:
  0.30` in `hardware.yaml`). Raise it to 0.5 for a 30° stroke. When
  `imu.enabled` is true, both the encoder and IMU criteria must pass. IMU is
  off by default (source enables it by default); calibration returns to the
  pre-calibration pose instead of leaving the arm at the calibration pose.
- **E-stop**: the motor-feedback criteria are ported; the manual "no coasting" check
  is still recommended on the floor.
