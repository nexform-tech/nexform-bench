[English](setup.md) | 简体中文

本文说明如何安装、验证并运行 NexForm Bench。

# 安装与验证

## 前置条件

- Python 3.10 及以上（CI 用 3.12）。
- Git。
- 运行 PyQt5 上位机需要桌面会话；测试项与自动化测试是无头的。
- 跑真实硬件时，三套 SDK 已随仓内置在 `sdk/`，不需要另装。
- 可选：IMU 方向检查要 `numpy`（`.[imu]`）；擦除激活要 `pyusb` +
  `libusb-package`（`.[production]`）；烧录固件要另行安装 `pyocd`。

## 1. 安装依赖

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -e ".[test]"
# 可选功能
pip install -e ".[imu]"          # WT9011DCL IMU 方向检查
pip install -e ".[production]"   # DFU 擦除激活
```

## 2. 验证

```bash
pytest
PYTHONPATH=src python -m nexform_bench --check
```

`--check` 会报告：

- 发现的测试项数量与清单错误；
- SDK 实际导入路径（必须落在 `config/hardware.yaml` 的 `sdk_paths` 里）；
- 日志目录与上传队列是否可写。

预期：测试全绿，`--check` 退出码 0。

## 3. 配置

- `config/bench.yaml`：标题、台架号、型号、服务端、上传重试、占位服务、本工位禁用项（`disabled_items`，glob）。
- `config/hardware.yaml`：SDK 路径、串口、CAN、夹爪标定、位姿、动作幅度、IMU。
- `config/criteria.yaml`：现场判据覆盖。
- `config/production.yaml`（可选）：烧录/辨识的工具默认值。从
  `config/production.yaml.example` 复制；真实文件已 gitignore。激活信息写在
  `items/service/010_activate.py` 顶部。

三套 SDK 已内置在 `sdk/`，`sdk_paths` 指向那里，`--check` 会断言实际导入的
副本。本地开发 SDK 时可用 `NEXFORM_BENCH_SDK_PATHS` 覆盖。

## 4. 运行

```bash
nexform-bench                  # 正常启动
nexform-bench --mock           # 本机占位认证 + 真实硬件
nexform-bench --fake           # 不碰硬件 + 本机占位认证
```

`--fake` 的占位账号：`tester / litearm123`，或管理员 `admin / admin123`。

没有安装时：

```bash
PYTHONPATH=src python -m nexform_bench --fake
```

## 5. 真机联调顺序

1. `arm.pretest`：只读，确认固件、授权、关节参数。
2. `arm.home`：回零。
3. `arm.direction`、`arm.zero_g`：小幅动作与漂移。要用 IMU 判据时先设
   `imu.enabled: true` 并确认 `imu.cal_file`。
4. `arm.estop`：手放物理急停，先在 J1 上做。
5. `arm.repeat`：先填 `test_a` / `test_b` 位姿。
6. `arm.finalizer`：回零并保持使能。

每次只勾一个测试项。`arm.motor_zero` 是破坏性产线步骤（固件 ≥ 1.14.2、写电机
Flash），必须单独跑并有人托住轴。产线服务命令见
[产线工具](production-tools.zh-CN.md)。

## 排障

### PyQt5 安装失败

使用 Python 3.12 与干净虚拟环境；PyQt5 5.15.11 对受支持的 CPython 版本有 wheel。

### 导入到了错误的 SDK

`--check` 会显示实际路径，并在路径不在 `sdk_paths` 内时失败。联调时用
`NEXFORM_BENCH_SDK_PATHS` 指向目标源码，或修改 `config/hardware.yaml`。

### 启动报"无法连接服务器"

确认 `config/bench.yaml` 的 `server.base_url`，或先用 `--mock` / `--fake` 走本机占位服务。
