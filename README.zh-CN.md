[English](README.md) | 简体中文

NexForm Bench 是 NexForm 产品体系的出厂测试台。操作员登录后勾选要跑的测试项、调整顺序并执行；每次运行写入本地台账与日志，并异步上传到产线服务端。**每个测试项都是一个独立的 Python 文件**，新增、替换或调整测试不需要改上位机。

# NexForm Bench

本仓库是对 [`litearm-production-host`](https://github.com/nexform-tech/litearm-production-host) 的干净重写。旧仓库只作为行为参考，不复制其代码。

## 已实现

- **登录**：复用旧仓已验证的 `/api/v1` 客户端、登录框与本机占位服务。
- **机械臂编号**：每次运行必须填写机械臂编号，可手工录入或用扫码枪（等同键盘输入）；编号写进 `run.json`、台账索引、上传 metadata 与运行历史。
- **选择脚本**：主界面勾选本次要跑的测试项；脚本所在目录动态生成 **Tab 页**（页名就是目录名，没有硬编码分组）。**开始测试只运行当前 Tab 页里勾选的项**；每个 Tab 页默认勾选其中所有可用项。标为未启用的项默认不勾选，但操作员可以手工勾选，强制纳入本次运行。**全选 / 全不选**作用于所有 Tab 页；全选会把未启用项也按「手动启用」勾上。
- **指定顺序**：上移 / 下移调整执行顺序，行顺序就是执行顺序。
- **执行框架**：每次运行一个独立子进程；单项异常只标失败并继续，超时/停止/急停中止整轮并触发安全回调。
- **日志**：按 `日期 / 运行 id` 归档，含 `run.json`、`events.jsonl`、`console.log`、`items/NN_<测试项>.log`。
- **故障监控**：压力测试运行中由测试项一侧采样机械臂状态，底部「故障」页实时显示哪根轴、原因与处置；故障出现时自动翻页，运行结束后保留最后一次快照。
- **方向检查（人工确认）**：`arm.direction` 逐关节推一步（默认 20°，速度跟随界面「运动速度」/ `arm.speed`），方向检查期间弹出一个常驻窗口，实时显示按实测关节角渲染的 URDF 模型位姿；停稳后启用判定按钮（方向正确 / 装反 / 重新检测该关节 / 中止检测）；编码器仍检查「几乎没动」与串扰。不再使用 DXL360S 蓝牙水平仪或末端 IMU。
- **动力学辨识**：`arm.identify` 调用外部 `10_identify`（路径在 `config/hardware.yaml` 的 `identify.tool`），在零重力项之前跑 96 参数辨识；结果存本次运行目录的 `identify/`，写回固件 RAM，再用 `save_params()`（0x25）固化到 Flash；`identify/SN_*.yaml` 还会作为**独立上传记录**（`schema=nexform.bench.identify.v1`，原始载荷为 YAML 的 gzip）入队；辨识参数同时作为 `identify_params` 事件写入 `events.jsonl`，随运行日志一起上传。
- **运行前后置（激活 / 擦除授权）**：每次真实运行在第一个测试项之前**进程内**激活板子（读 `0x2F` → 领凭据 → `0x3F` 写入 → 回读），在所有测试项之后（**停止/急停也执行**）调用 `erase_license.py`（`0x15` 进 DFU → 擦 sector 6 → reset → 重连回读 `state == 0`）。两个钩子都在进程内执行，不再依赖外部产线上位机仓库：在 `config/hardware.yaml` 的 `lifecycle` 段配置即可；云端凭据来自 `config/production.yaml`（把 `production.yaml.example` 复制后填写联系人；独立二进制放到可执行文件旁），离线则用 `license_file`。DFU 擦除使用随包的 pyusb + libusb；Linux 下需要一次性的 `0483:df11` udev 规则（报错信息会打印可直接执行的命令）。`--fake` / `--dry-run` 不执行。擦除前会失能，臂可能下垂。界面顶栏另有「激活」「擦除」两个手动按钮（非 fake、空闲时可用）。
- **末端质量/质心配置**：`config/hardware.yaml` 的 `end_effector.mass_kg` / `com_m` 在每次机械臂会话连接后写入固件（`0x28` item 4/5）；`mass_kg` 为空 = 不写，保持固件现值。
- **运行速度**：界面「运动速度」是 movej 倍率；「轨迹回放速度」是老化/满行程的轨迹时间倍率（0.00–20.00×，1.00 = 原始时间轴，**0.00 = 自动按固件逐关节 `vel_max` 的硬件上限**）。实际运行会按固件 `vel_max` 封顶（老化轨迹默认约 4.49×），两项都在开始时写入本次运行的 `hardware.yaml`；单项 `criteria` 仍可覆盖轨迹速度。
- **手工零重力**：工具条上的 **进入零重力 / 退出零重力** 切换重力补偿拖动模式，方便手教。必要时先使能；固件安装方向与 `arm.gravity` 不符时拒绝进入；退出后保持当前位姿。零重力期间其它机械臂动作全部置灰，急停始终可用。
- **运行历史**：按日期、测试项、脚本片段、结果过滤本地台账，直接跳到运行目录。
- **上传**：跑完先落盘；`var/outbox/pending/` 每 30 秒重传一次，成功删除，4xx 移到 `failed/`，断网下次再传。
- **部署自检**：`--check` 检查测试项清单、SDK 来源、日志/队列目录可写性。

本台架只测整臂；硬件层用 `litearm-python`（随仓内置在 `sdk/`）。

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
pytest                         # 框架、契约与端到端测试
```

没有安装时也可以直接跑：

```bash
PYTHONPATH=src python -m nexform_bench --fake     # 账号 tester / litearm123
```

## 独立二进制

从 GitHub Release 下载 `nexform-bench-<version>-linux-amd64`，加执行权限后直接
运行。它内置 Python、Qt、三个 SDK 和测试项脚本，**目标机不需要安装 Python**。

```bash
chmod +x nexform-bench-0.1.0-linux-amd64
./nexform-bench-0.1.0-linux-amd64 --fake    # 离线演示
```

日志与 `var/` 写在 exe 旁；目录不可写时回退到 `~/.local/share/nexform-bench`。
仍需 Linux x86_64、glibc、X11，以及 udev/CAN 的设备权限。

## 发布

Conventional Commits 合入 `main` 后触发 semantic-release（打 tag、建 GitHub
Release）；`package` 作业构建 sdist 与 wheel，`binary` 作业构建**自包含的
Linux 可执行文件**（Python、Qt、SDK、测试项全部内置），
每次构建前自动拉取 GitHub 上最新的 `litearm-python`。PR 也会先构建包和二进制，
坏掉的打包配置在产生 tag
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

`litearm-python` SDK 已随仓内置在 `sdk/`；
`config/hardware.yaml` 的 `sdk_paths` 指向这里，源码运行与独立二进制使用同一份代码。共用层在导入后断言 `__file__` 落在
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

- **真机验证（2026-11-30）**：整臂 7 项已在真机（`Litearm1.12.3-7J`）通过。
- **方向检查（人工确认）**：已在假 SDK 下跑通；人工弹窗流程尚未上真机验证。
- **独立二进制**：CI 里已构建并自检（`--check`、冻结 listing/child），但尚未接真机跑过。
- **判据标定**：`arm.repeat` 的 `max_range_mm` 沿用原产线 0.5 mm，须在真机标定。
- **重复定位**：零重力拖到目标点 + `movej_sync` 往返已在假 SDK 下跑通，
  尚未真机验证。
- **上传粒度**：一次运行一条记录；若服务端要求每项一条，需要先注册 `testItem`。

## 文档

- [文档索引](docs/index.zh-CN.md)
- [架构](docs/architecture.zh-CN.md)
- [测试项编写](docs/item-authoring.zh-CN.md)
- [安装与验证](docs/setup.zh-CN.md)

## 许可证

NexForm 内部仓库，不对外分发。
