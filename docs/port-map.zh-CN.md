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
| `07_重复定位精度.py` | `items/arm/060_repeat.py` | ⚠ 口径不同 | 本项用 **TCP 散布**自动判；源脚本是零重力录制 + 千分表人工读数 |
| `08_空载老化.py` | `items/arm/070_aging.py` | ✅ | 回放 `traj_aging_all.csv`，监温度/故障，结束回零 |
| `09_软限位截断.py` | `items/arm/080_soft_limit.py` | ✅ | 从固件读 J1/J4 软限位，推向限位外验证截断；默认需人工确认 |

判据来源：旧仓 `criteria.py` 与脚本 `main()` 里的参数名；轨迹来自
`new_arm_joint_range_20261014`。

## 产线服务脚本（2026-12-02）

这六个独立脚本不是测试项，而是产线操作。其中两个属于整臂测试、已改成测试项；
四个服务操作收成一个 CLI。

| 源脚本 | 本仓库实现 | 状态 | 说明 |
| --- | --- | --- | --- |
| `04_方向检查.py` | `items/arm/040_direction.py` + `items/_common/{imu,direction}.py` | ✅ | 编码器判据 + 可选 WT9011DCL IMU 轴判定；内置安装标定，`imu_calibrate` 可重标 |
| `06_SDK自动标零.py` | `items/arm/090_motor_zero.py` | ✅ | 0x23 放宽、100 Hz MIT 寻位、q_zero、0x0C 写零、恢复限位、重新使能 |
| `激活.py` | `items/service/010_activate.py` + `items/_common/production/` | ✅ | 云端或本地凭据；回读 0x2F |
| `擦除激活.py` | `items/service/020_erase_license.py` + `items/_common/production/dfu.py` | ✅ | DFU udev 预检、扇区 6 擦除（忙时长闸）、UID 核对后回读 |
| `烧录固件.py` | `items/service/030_flash.py` + `items/_common/production/flash.py` | ✅ | pyocd / DAPLink，`.bin/.hex/.elf`，使能预检 |
| `机械臂参数辨识.py` | `items/service/040_identify.py` + `items/_common/production/identify.py` | ✅ | SDK 握手、reset/enable、内置 `10_identify`、SN 模板校验 |

四个服务操作同时以 `items/service/` 包装项暴露，界面里会出现 `service` Tab
（默认未启用）。

与源脚本的差异：

- 不依赖 `litearm-production-host`：激活客户端、DFU 引擎、udev 预检都在本仓重写。
- 去掉 `/home/qql/...` 硬编码：SDK 路径来自 `config/hardware.yaml`，产线参数来自
  `config/production.yaml`（可选，已 gitignore）。
- IMU 安装旋转保留在 `items/_common/imu.py` 作为内置值；外部覆盖走
  `imu.cal_file`。

## 前置 / 电机 / 末端（尚未移植）

| 源脚本 | 依赖 | 现状 |
| --- | --- | --- |
| `前置测试.py` | 直连 USB-CAN，**要求拔掉 STM32**；CAN 稳定性 / 标零（0xFE+0xAA）/ 参数写回 | 待移植 |
| `电机测试.py` | 直连 USB-CAN；身份闸门 / 参数比对写回 / 快筛 | 待移植（现有 `motor.can`/`motor.check` 只是最小子集） |
| `电机标ID.py` | 直连 USB-CAN；写 MST_ID/ESC_ID + 存 Flash + 回读 | 待移植（写 Flash 不可逆） |
| `末端测试.py` | 直连 USB-CAN；识别夹爪/灵巧手、SN、动作循环 | 部分：`ee.gripper_cycles` / `ee.hand_cycles` / `ee.finalizer` 已覆盖动作；识别与 SN 待补 |

这三套都依赖 `litegrip.can` 的裸寄存器与写 Flash 路径，且需要把 STM32 拔掉（前置/电机）
或接上末端执行器（末端）。本机当前接的是整臂，因此先交付整机 9 项。

## 与源脚本的刻意差异

- **重复定位**：源脚本靠千分表人工读数；本项用 TCP 位置散布自动判，阈值 0.5 mm。
  若必须沿用千分表口径，可另建一个带人工读数的项。
- **零重力**：本项按产线要求改为**固定点位**（`zero_g_poses`）：逐点 movej → 进零重力 → 保持 3 s → 测各轴变化；不再由人拖拽。
- **方向检查**：源脚本默认 30° 点动；本项默认 17.2°（`hardware.yaml` 的
  `arm.step_rad: 0.30`），想接近源脚本可设 0.5。`imu.enabled` 为 true 时，
  编码器与 IMU 两套判据都要通过。IMU 默认关闭（源脚本默认开启）；标定结束后回到标定前
  位形，不停在标定姿态。
- **产线工具**：没有独立 CLI，四个操作都是 `service.*` 测试项。SDK 路径来自
  `config/hardware.yaml`；辨识输出总是写不冲突的新文件，不再交互询问覆盖。
- **急停**：源脚本的电机反馈判据已并入本项（锁存 / 尾部速度）；人工「无滑行」确认
  仍建议现场做。
