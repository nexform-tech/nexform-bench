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
| `07_重复定位精度.py` | `items/arm/060_repeat.py` | ⚠ different metric | TCP spread instead of the dial-gauge readings |
| `08_空载老化.py` | `items/arm/070_aging.py` | ✅ | Replays `traj_aging_all.csv`; temperature/faults; homes at the end |
| `09_软限位截断.py` | `items/arm/080_soft_limit.py` | ✅ | Reads J1/J4 limits from firmware, drives past them, verifies clamping |

Criteria come from the old `criteria.py` and the parameter names in each script's
`main()`; trajectories come from `new_arm_joint_range_20261014`.

## Production / service scripts (2026-12-02)

These six standalone scripts are not test items; they are production operations.
The two that test the arm became items, the four service operations became one CLI.

| Source script | Here | Status | Notes |
| --- | --- | --- | --- |
| `04_方向检查.py` | `items/arm/040_direction.py` + `items/_common/{imu,direction}.py` | ✅ | Encoder criteria plus optional WT9011DCL IMU axis check; built-in mount, `imu_calibrate` re-runs calibration |
| `06_SDK自动标零.py` | `items/arm/090_motor_zero.py` | ✅ | 0x23 widen, 100 Hz MIT seek, q_zero, 0x0C write, limit restore, re-enable |
| `激活.py` | `items/service/010_activate.py` + `items/_common/production/` | ✅ | Cloud or local credential; reads back 0x2F |
| `擦除激活.py` | `items/service/020_erase_license.py` + `items/_common/production/dfu.py` | ✅ | DFU udev preflight, sector 6 erase with busy-time guard, UID-checked read-back |
| `烧录固件.py` | `items/service/030_flash.py` + `items/_common/production/flash.py` | ✅ | pyocd / DAPLink, `.bin/.hex/.elf`, enable precheck |
| `机械臂参数辨识.py` | `items/service/040_identify.py` + `items/_common/production/identify.py` | ✅ | SDK handshake, reset/enable, bundled `10_identify`, SN template validation |

The four service operations are also exposed as `items/service/` wrappers, so
they appear in the host's `service` tab (not enabled by default).

Differences from the source scripts:

- No dependency on `litearm-production-host`; the activation client, DFU engine
  and udev preflight are reimplemented here.
- Hard-coded `/home/qql/...` paths are gone: SDK paths come from
  `config/hardware.yaml`; flash/identify defaults may come from the optional
  gitignored `config/production.yaml` or from item criteria.
- The IMU install rotation stays in `items/_common/imu.py` as a built-in value
  with an external override at `imu.cal_file`.

## Pretest / motor / end effector (not ported yet)

| Source script | Depends on | Status |
| --- | --- | --- |
| `前置测试.py` | Raw USB-CAN, **STM32 unplugged**; CAN stability / zero (0xFE+0xAA) / parameter write-back | Pending |
| `电机测试.py` | Raw USB-CAN; identity gate / parameter sync / screening | Pending (`motor.can` / `motor.check` are only a minimal subset) |
| `电机标ID.py` | Raw USB-CAN; write MST_ID/ESC_ID + save flash + read-back | Pending (flash write is irreversible) |
| `末端测试.py` | Raw USB-CAN; detect gripper/hand, SN, cycles | Partial: cycle items exist; detection/SN pending |

These depend on `litegrip.can` raw registers and flash writes, and need the STM32
unplugged (pretest/motor) or an end effector attached. This bench currently has the
full arm only, so the full-arm nine are delivered first.

## Deliberate differences

- **Repeatability**: the source uses dial-gauge readings; here it is the TCP spread
  with a 0.5 mm limit. A dial-gauge item can be added if that exact method is required.
- **Zero gravity**: fixed poses (`zero_g_poses`): movej to each pose, enter zero gravity, hold 3 s, measure each joint change; no operator dragging.
- **Direction**: the source jogs 30° by default; here 17.2° (`arm.step_rad:
  0.30` in `hardware.yaml`). Raise it to 0.5 for a 30° stroke. When
  `imu.enabled` is true, both the encoder and IMU criteria must pass. IMU is
  off by default (source enables it by default); calibration returns to the
  pre-calibration pose instead of leaving the arm at the calibration pose.
- **Production tools**: there is no separate CLI; the four operations are
  `service.*` items. SDK paths come from `config/hardware.yaml`; identification
  writes a non-conflicting output file instead of prompting to overwrite.
- **E-stop**: the motor-feedback criteria are ported; the manual "no coasting" check
  is still recommended on the floor.
