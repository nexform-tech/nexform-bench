[English](README.md) | 简体中文

NexForm Bench 是 NexForm 产品体系的出厂测试台。操作员登录后勾选要跑的测试项、调整顺序并执行；每次运行写入本地台账与日志，并异步上传到产线服务端。**每个测试项都是一个独立的 Python 文件**，新增、替换或调整测试不需要改上位机。

# NexForm Bench

本仓库是对 [`litearm-production-host`](https://github.com/nexform-tech/litearm-production-host) 的干净重写。旧仓库只作为行为参考，不复制其代码。

## 已实现

- **登录**：复用旧仓已验证的 `/api/v1` 客户端、登录框与本机占位服务。
- **选择脚本**：主界面勾选本次要跑的测试项；脚本所在目录动态生成 **Tab 页**（页名就是目录名，没有硬编码分组）。**开始测试只运行当前 Tab 页里勾选的项**；每个 Tab 页默认勾选其中所有可用项。标为未启用的项默认不勾选，但操作员可以手工勾选，强制纳入本次运行。**全选 / 全不选**作用于所有 Tab 页；全选会把未启用项也按「手动启用」勾上。
- **指定顺序**：上移 / 下移调整执行顺序，行顺序就是执行顺序。
- **执行框架**：每次运行一个独立子进程；单项异常只标失败并继续，超时/停止/急停中止整轮并触发安全回调。
- **日志**：按 `日期 / 运行 id` 归档，含 `run.json`、`events.jsonl`、`console.log`、`items/NN_<测试项>.log`。
- **故障监控**：压力测试运行中由测试项一侧采样机械臂状态，底部「故障」页实时显示哪根轴、原因与处置；故障出现时自动翻页，运行结束后保留最后一次快照。
- **带 IMU 的方向检查**：`arm.direction` 保留编码器判据，并可接维特 WT9011DCL 末端 IMU 验证真实旋转轴；内置一套安装标定，换夹具后可重新标定。
- **SDK 自动标零**：`arm.motor_zero` 移植产线贴挡标零流程（0x23 放宽、MIT 寻位、0x0C 写零），每轴写零前人工确认。
- **产线工具**：`activate` / `erase-license` / `flash` / `identify` 收在一个 CLI（`nexform-bench-production`），同时也作为 `service` Tab 里的 4 个测试项出现（默认未启用，需手工勾选）。
- **运行历史**：按日期、测试项、脚本片段、结果过滤本地台账，直接跳到运行目录。
- **上传**：本地优先，断网重试、幂等；先落盘再上传。
- **部署自检**：`--check` 检查测试项清单、SDK 来源、日志/队列目录可写性。

测试项骨架覆盖整臂、夹爪、灵巧手与单电机；硬件层只用三套 SDK：
`litearm-python`、`litegrip-python`、LinkerHand SDK。

## 安装

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -e ".[test]"
```

## 运行

```bash
nexform-bench                  # 正常启动（连 config/bench.yaml 的服务器）
nexform-bench --check          # 只做部署自检
nexform-bench --mock           # 本机占位认证 + 真实硬件（真机联调）
nexform-bench --fake           # 不碰硬件，强制本机占位服务
nexform-bench-items            # 命令行列出测试项
nexform-bench-production activate|erase-license|flash|identify
pytest                         # 框架、契约与端到端测试
```

没有安装时也可以直接跑：

```bash
PYTHONPATH=src python -m nexform_bench --fake     # 账号 tester / litearm123
```

## 独立二进制

从 GitHub Release 下载 `nexform-bench-<version>-linux-amd64`，加执行权限后直接
运行。它内置 Python、Qt、三个 SDK、测试项脚本，以及 `10_identify`、pyocd，
**目标机不需要安装 Python**。

```bash
chmod +x nexform-bench-0.1.0-linux-amd64
./nexform-bench-0.1.0-linux-amd64 --fake    # 离线演示
```

日志与 `var/` 写在 exe 旁；目录不可写时回退到 `~/.local/share/nexform-bench`。
仍需 Linux x86_64、glibc、X11，以及 udev/CAN 的设备权限。

## 发布

Conventional Commits 合入 `main` 后触发 semantic-release（打 tag、建 GitHub
Release）；`package` 作业构建 sdist 与 wheel，`binary` 作业构建**自包含的
Linux 可执行文件**（Python、Qt、SDK、测试项、pyocd、`10_identify` 全部内置），
每次构建前自动拉取 GitHub 上最新的 `litearm-python` 与 `litegrip-python`，
灵巧手 SDK 固定仓内版本。PR 也会先构建包和二进制，坏掉的打包配置在产生 tag
之前就会被拦下。本仓库是
内部产品，**不发布到 PyPI**。详见 [发布与打包](docs/release.zh-CN.md)。

## 新增测试项

在 `items/`（或现场覆盖层 `items_local/`）下放一个 `.py`：

```python
ITEM = {
    "id": "arm.estop",
    "title": "软件急停 + 复位",
    "domain": "arm",
    "order": 30,
    "requires": ["stm32"],
    "description": "运动中触发急停，检查锁存与收敛。",
    "timeout_s": 120,
    "test_item": "arm.full.bare",
    "criteria": {"tail_eps": 0.01},
}

def run(ctx):
    ctx.info("开始")
    if not ctx.confirm("物理急停可达？"):
        return ctx.fail("操作员取消")
    ctx.on_safety_stop(lambda reason: ctx.warn(f"安全停止：{reason}"))
    ctx.sleep(0.5)
    return ctx.pass_("完成", data={"tail_dq": 0.0})
```

- `items_local/` 里的同名 `id` 覆盖 `items/`，软件升级不会冲掉现场改动。
- 文件顶层不要碰硬件（发现阶段会导入）；硬件操作放进 `run(ctx)`。
- 不要 import PyQt5；人工确认走 `ctx.confirm` / `ctx.choose`。
- 收尾不要失能机械臂；回位与释放交给最后的收尾项。
- 判据默认值写在 `ITEM["criteria"]`，现场覆盖用 `config/criteria.yaml`。

完整契约见 [测试项编写](docs/item-authoring.zh-CN.md)。

## 硬件配置与 SDK

硬件参数在 `config/hardware.yaml`；判据覆盖在 `config/criteria.yaml`；本工位不支持的测试项用 `config/bench.yaml` 的 `disabled_items`（glob）默认禁用，不在 `items_allow` 里的项也标为未启用。两类项都仍显示在列表里，并按脚本目录分组。

三个硬件 SDK 已随仓内置在 `sdk/`；`config/hardware.yaml` 的 `sdk_paths` 指向
这里，源码运行与独立二进制使用同一份代码。共用层在导入后断言 `__file__` 落在
这些目录里，落错直接失败；每个测试项的运行日志会记录 SDK 实际来源。本地开发
SDK 时可用 `NEXFORM_BENCH_SDK_PATHS` 覆盖。

## 日志布局

```text
logs/
  2026-11-29/
    20261129-101500-ab12/
      run.json            本次运行记录（原子写）
      run_meta.json       环境快照：清单/判据/硬件配置/平台
      events.jsonl        结构化事件（含 ts / item / script）
      console.log         测试项的 stdout/stderr
      items/
        00_arm.estop.log  单项完整日志（开始/结束/data/每条日志/进度）
      traces/             测试项写的采样/证据文件
  index.jsonl           总索引：日期 / 运行 / 操作员 / 测试项 / 脚本 / 结论
```

## 已知缺口

- **真机验证（2026-11-30）**：整臂 7 项已在真机（`Litearm1.12.3-7J`）通过；末端执行器与单电机项因本工位未接硬件，尚未验证（已用 `disabled_items` 默认禁用）。
- **产线迁移**：IMU 方向检查、`arm.motor_zero` 与 4 个 `service.*` 工具只做了离线/假 SDK 验证，尚未上真机。
- **独立二进制**：CI 里已构建并自检（`--check`、冻结 listing/child/pyocd/identify），但尚未接真机跑过。
- **标零**：`arm.motor_zero` 要求固件 ≥ 1.14.2，且写电机 Flash 不可逆；已在 `config/bench.yaml` 默认禁用，常规测试不会带上它。必须单独跑并有人托住轴再确认。四个产线工具既有 CLI，也作为 `service` Tab 里的 `service.*` 测试项出现（默认未启用）。
- **电机身份 / 参数比对**：`litegrip.can` 的 `read_param` 可补；`save_params` 写 Flash 不可逆，不自动做。
- **判据标定**：`arm.repeat` 的 `max_range_rad`、夹爪 `min_stroke_mm` 是占位值，须真机标定。
- **上传粒度**：一次运行一条记录；若服务端要求每项一条，需要先注册 `testItem`。

## 文档

- [文档索引](docs/index.zh-CN.md)
- [架构](docs/architecture.zh-CN.md)
- [测试项编写](docs/item-authoring.zh-CN.md)
- [产线工具](docs/production-tools.zh-CN.md)
- [安装与验证](docs/setup.zh-CN.md)

## 许可证

NexForm 内部仓库，不对外分发。
