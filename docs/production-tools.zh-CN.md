[English](production-tools.md) | 简体中文

本文说明产线操作：激活、擦除激活、固件烧录与参数辨识。

# 产线工具

这些是 `items/service/` 下的测试项，显示在界面的 `service` Tab 里。它们默认
未启用（`items_allow` 是 `arm.*`），需要操作员手工勾选；每次运行照常写台账、
上传，和普通测试项一致。

没有独立的命令行入口：实现在 `items/_common/production/`，`items/service/`
下的测试项就是它的入口。

| 测试项 | 作用 |
| --- | --- |
| `service.activate` | 写激活记录（`0x3F`） |
| `service.erase_license` | DFU 擦除授权扇区 6 |
| `service.flash` | pyocd / DAPLink（SWD）烧录固件 |
| `service.identify` | 运行参数辨识 |

## 配置

- `service.activate` 不需要配置文件：激活地址与联系人写在
  `items/service/010_activate.py` 顶部（换产线时改那里）。`license` 与 `url`
  判据仍可覆盖凭据来源和服务地址。
- `service.flash`、`service.identify` 的设置都走判据；如果存在
  `config/production.yaml`，它的 `flash` / `identify` 段提供默认值。需要时
  从 `config/production.yaml.example` 复制，真实文件已 gitignore。

判据默认值在各测试项的 `ITEM["criteria"]`，可在 `config/criteria.yaml` 覆盖，
单独运行时可加 `--set`。

## service.activate

通过 `CMD_ACTIVATE 0x3F` 写授权记录。

- 凭据来源：云端（默认，提交测试项内置的联系人），或 `license` 判据指向
  `lic.json` 的本地文件。
- 先读 `0x2F`；已激活的设备不重复写，除非 `force` 为 true。
- 机械臂已使能时拒绝写入；`disable` 会先失能，有负载时必须先支撑。
- 写入后回读 `0x2F`，仍未激活即判失败。

## service.erase_license

通过 ROM bootloader 只擦授权扇区 6（`0x080C0000`）。

- 本项默认 `disable: true`：整臂测试收尾 `arm.finalizer` 会保持使能，因此先
  请求「已支撑、可以失能」确认，失能并回读确认 `enabled == false` 后才进
  DFU。判据改成 `disable: false` 可恢复「必须先手动失能」的旧行为。
- **进 DFU 之前**检查 DFU 权限；打不开 `0483:df11` 时进入 DFU 会把板子卡在
  bootloader。Linux 上可自动安装 udev 规则，`repair: false` 关闭该行为。
- 擦除成功要求设备忙时长 > 0.15 s；假擦除只忙 ~11 ms，会被拒绝。
- `leave(reset)` 后轮询重连，核对 UID 与原板一致且 `state == 0`。

## service.flash

通过 DAPLink/CMSIS-DAP 探针用 `pyocd`（SWD）烧录，不走 DFU。

- `firmware` 判据为空时本项跳过。
- 支持 `.bin`（需要 `addr`）、`.hex`、`.elf`。
- 机械臂已使能时拒绝烧录：SWD halt 会停 TIM3，电机约 100 ms 内松力。
  `disable` 在确认后失能。
- 默认 target `stm32h723xx`、400 kHz、`attach`（H723 的 `halt` /
  `under-reset` 会因 DBGMCU ID 读 0 失败）。
- 烧录后等 CDC 重枚举并读固件版本；CDC 没回来只告警，不算烧录失败。

## service.identify

运行参数辨识。

- 固件握手、reset、enable 走 `litearm-python` SDK；只需要 `10_identify`
  一个外部可执行文件。它已随仓放在 `vendor/identify/`，可用 `bin_dir` 判据覆盖。
- 只支持 7J 机械臂（`firmware: LitearmX.Y.Z-7J | n = 7`）。
- reset + enable 后跑傅里叶激励；reset 可能短暂失去保持力矩，请托住机械臂、
  清空工作区。
- 校验 SN 模板（7 个 `dynamics_parameters` 块、16 个必需键），把最新的
  `SN_*.yaml` 导出到运行目录（或 `output` 判据指定的位置）。

## 相关测试项

两个整臂测试在 `items/arm/`：

- `arm.direction`（`items/arm/040_direction.py`）：编码器判据 + 可选维特
  WT9011DCL IMU 轴判定。在 `config/hardware.yaml` 配 `imu.enabled`、
  `imu.port`、`imu.cal_file`。重标安装旋转：
  `python items/arm/040_direction.py --yes --set imu_calibrate=true`。
- `arm.motor_zero`（`items/arm/090_motor_zero.py`）：要求固件 ≥ 1.14.2；
  每轴放宽限位、撞两侧硬限位、开到 q_zero，操作员确认托住后用 `0x0C` 写零。
  写入不可逆，所以在 `config/bench.yaml` 的 `disabled_items` 里**默认禁用**：
  默认不勾选，只能在专门标零时手工勾选。结束后恢复原软限位并重新使能。

## 依赖

| 功能 | 安装 | 说明 |
| --- | --- | --- |
| IMU 方向检查 | `pip install -e ".[imu]"` | numpy |
| 擦除激活 | `pip install -e ".[production]"` | pyusb + libusb-package |
| 烧录固件 | 另行安装 `pyocd` | 外部工具 |
| 参数辨识 | 内置 `vendor/identify/10_identify` | 不需要 C++ 构建 |
