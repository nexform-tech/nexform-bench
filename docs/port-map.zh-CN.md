[English](port-map.md) | 简体中文

本文记录从产线上位机脚本（`上位机测试项脚本/产线上位机`）到本框架测试项的映射。

# 移植映射

## 整机测试（9/9 已移植）

| 源脚本 | 本仓库测试项 | 状态 | 说明 |
| --- | --- | --- | --- |
| `01_CAN复测.py` | `items/arm/015_can_retest.py` | ✅ | 状态帧 7 轴齐全 / 刷新间隔 / 故障；时长默认 300 s |
| `02_回零.py` | `items/arm/020_home.py` | ✅ | SDK `home()`，每轴偏差判据 |
| `03_软件急停与复位.py` | `items/arm/030_estop.py` | ✅ | J1 运动中急停；锁存 / 尾部速度 / 复位回起点 |
| `04_方向检查.py` | `items/arm/040_direction.py` | ✅ 已升级 | 逐轴点动 + 串扰；可选末端 IMU 轴判定与安装标定 |
| `05_零重力拖拽漂移.py` | `items/arm/050_zero_g.py` | ✅ | 逐点 movej → 进零重力 → 保持 3 s → 测各轴变化；点位在 `hardware.yaml` 的 `zero_g_poses` |
| `06_关节满行程.py` | `items/arm/065_joint_range.py` | ✅ | 回放 `assets/trajectories/joint_range/` 教学轨迹；跟随/过冲/持位抖动 |
| `07_重复定位精度.py` | `items/arm/060_repeat.py` | ✅ 口径一致 | 零重力拖动录制 → 复现 3 次 → 千分表 4 次人工读数，极差 ≤ 0.5 mm |
| `08_空载老化.py` | `items/arm/070_aging.py` | ✅ | 回放 `traj_aging_all.csv`，监温度/故障，结束回零 |
| `09_软限位截断.py` | `items/arm/080_soft_limit.py` | ✅ | 从固件读 J1/J4 软限位，推向限位外验证截断；默认需人工确认 |

判据来源：旧仓 `criteria.py` 与脚本 `main()` 里的参数名；轨迹来自
`new_arm_joint_range_20261014`。

## 追加脚本（2026-12-02）

两个独立测试脚本已移植为整臂测试项：

| 源脚本 | 本仓库实现 | 状态 | 说明 |
| --- | --- | --- | --- |
| `04_方向检查.py` | `items/arm/040_direction.py` + `items/arm/040_direction.py`（自包含） | ✅ | 编码器判据 + 可选 WT9011DCL IMU 轴判定；内置安装标定，`imu_calibrate` 可重标 |
| `06_SDK自动标零.py` | `items/arm/090_motor_zero.py` | ✅ | 0x23 放宽、100 Hz MIT 寻位、q_zero、0x0C 写零、恢复限位、重新使能 |

激活、擦除激活、烧录固件、参数辨识**不属于**本测试台；这里只做测试上位机。

## 前置 / 电机 / 末端（尚未移植）

| 源脚本 | 依赖 | 现状 |
| --- | --- | --- |
| `前置测试.py` | 直连 USB-CAN，**要求拔掉 STM32**；CAN 稳定性 / 标零（0xFE+0xAA）/ 参数写回 | 待移植 |
| `电机测试.py` | 直连 USB-CAN；身份闸门 / 参数比对写回 / 快筛 | 待移植 |
| `电机标ID.py` | 直连 USB-CAN；写 MST_ID/ESC_ID + 存 Flash + 回读 | 待移植（写 Flash 不可逆） |
| `末端测试.py` | 直连 USB-CAN；识别夹爪/灵巧手、SN、动作循环 | 部分：`ee.gripper_cycles` / `ee.hand_cycles` / `ee.finalizer` 已覆盖动作；识别与 SN 待补 |

这三套都依赖 `litegrip.can` 的裸寄存器与写 Flash 路径，且需要把 STM32 拔掉（前置/电机）
或接上末端执行器（末端）。本机当前接的是整臂，因此先交付整机 9 项。

## 与源脚本的刻意差异

- **重复定位**：与源脚本口径一致。进零重力，人手把末端拖到顶住千分表并录制
  `record_s` 秒轨迹 → 读基准值 → 复现 `cycles` 次（默认 3 次），每次复现后再读
  千分表 → 4 个读数极差 ≤ `max_range_mm`（0.5 mm）判 PASS。
- **零重力**：本项按产线要求改为**固定点位**（`zero_g_poses`）：逐点 movej → 进零重力 → 保持 3 s → 测各轴变化；不再由人拖拽。
- **方向检查**：源脚本默认 30° 点动；本项默认 17.2°（`hardware.yaml` 的
  `arm.step_rad: 0.30`），想接近源脚本可设 0.5。`imu.enabled` 为 true 时，
  编码器与 IMU 两套判据都要通过。IMU 默认关闭（源脚本默认开启）；标定结束后回到标定前
  位形，不停在标定姿态。
- **急停**：源脚本的电机反馈判据已并入本项（锁存 / 尾部速度）；人工「无滑行」确认
  仍建议现场做。
