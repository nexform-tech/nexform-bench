[English](item-authoring.md) | 简体中文

本文说明如何编写、调试并上线一个测试项，面向测试开发与现场维护人员。

# 测试项编写

## 文件与发现

- 一个测试项 = 一个 `.py` 文件，放在 `items/` 下，按域建子目录（`arm/`、`ee/`、`motor/`）。
- `items_local/` 是现场覆盖层：同名 `id` 覆盖 `items/`，软件升级不会冲掉现场改动。
- 文件名与目录名以 `_` 开头的会被跳过；共享代码放 `items/_common/`。
- 界面把脚本所在目录显示为 **Tab 页**（`arm`、`ee`、`motor`……）；页名就是目录名，把文件移到别的目录，页就跟着变。
- 发现阶段会**导入**文件，所以文件顶层不能碰硬件、不能弹窗、不能长时间阻塞。

```text
items/
  _common/bench_hw.py     # 共用硬件会话（以下划线开头，不会被当成测试项）
  arm/010_pretest.py
  arm/030_estop.py
  ee/010_gripper_cycles.py
  motor/010_can.py
```

## 清单 `ITEM`

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `id` | 是 | 稳定标识，小写字母/数字/`.`/`_`/`-`，最长 64；同名覆盖 |
| `title` | 是 | 界面显示名 |
| `domain` | 否 | 分组，默认 `generic` |
| `order` | 否 | 列表初始顺序，默认 100；界面可再调整 |
| `requires` | 否 | 资源声明（如 `["stm32"]`），用于说明与后续调度 |
| `description` | 否 | 界面提示 |
| `timeout_s` | 否 | 单项超时；超时立即触发安全回调并中止整轮 |
| `test_item` | 否 | 上传时映射到哪个服务端 `testItem` |
| `criteria` | 否 | 判据默认值，字典：判据名 → 默认值 |
| `manual_judgement` | 否 | 是否依赖人工判定（仅元信息） |

## 入口 `run(ctx)`

```python
def run(ctx):
    if not ctx.confirm("急停可达、范围内无人？"):
        return ctx.fail("操作员取消")
    ...
    return ctx.pass_("完成", data={"tail_dq": 0.0})
```

返回值：

- `ctx.pass_(detail="", data={})`
- `ctx.fail(detail, data={})`
- `ctx.skip(reason)` —— 抛异常实现，前置条件不满足时用
- 也可以返回 `bool`、`dict` 或 `None`（`None` = 通过）

## `ctx` API

| 方法 | 说明 |
| --- | --- |
| `ctx.info / ok / warn / error(text)` | 写运行日志（带等级） |
| `ctx.progress(frac, text)` | 进度与提示 |
| `ctx.emit_event(kind, **fields)` | 发给界面的结构化事件（如硬件状态快照） |
| `ctx.confirm(question, default=False)` | 是/否，界面弹窗 |
| `ctx.choose(question, choices, default=None)` | 单选 |
| `ctx.verdict(question)` | 通过/不通过 |
| `ctx.sleep(seconds)` | **可中断**等待；停止时抛 `ItemAborted` |
| `ctx.check_abort()` | 主动检查是否已停止 |
| `ctx.criteria(name, default)` | 取判据（现场覆盖优先） |
| `ctx.put(key, value)` / `ctx.get(key)` | 跨测试项产物 |
| `ctx.on_safety_stop(fn)` / `ctx.clear_safety_stop()` | 注册/注销急停回调 |
| `ctx.fake` / `ctx.dry_run` | 离线模式标记 |
| `ctx.run_dir` | 本次运行目录；可写轨迹/证据文件（可能为 `None`） |

`ctx.on_safety_stop` 的回调在**控制线程**执行，可能被调用多次，必须幂等；
晚注册的回调也会立刻收到已发生的停止原因。

## 判据

- 默认值写在 `ITEM["criteria"]`。
- 现场覆盖写在 `config/criteria.yaml`：

```yaml
arm.estop:
  tail_eps: 0.02
```

- 测试项里用 `ctx.criteria("tail_eps", 0.01)` 读取。
- 没有实测依据时取**保守**（宽松）值，并在 `description` 里注明待标定。

## 硬件会话

共用层 `items/_common/bench_hw.py`：

```python
from _common import bench_hw as hw

with hw.arm_session(ctx, enable=True) as arm:
    q = hw.q_of(arm)
    arm.movej(q, speed=0.2)
```

| 会话 | SDK | 说明 |
| --- | --- | --- |
| `arm_session(ctx, enable=True)` | litearm-python | 打开 STM32；注册急停回调；关闭时不断言使能 |
| `gripper_session(ctx)` | litegrip-python | 连接、加载标定、使能；无标定拒绝动作 |
| `hand_session(ctx)` | LinkerHand SDK | 绕开顶层 `__init__` 的重依赖 |
| `motor_bus(ctx)` | litegrip.can | 单电机/CAN；注册失能回调 |

- 末端 IMU 不是会话：`items/_common/imu.py` 提供维特 USB 驱动与标定数学，
  只被 `arm.direction` 使用；只有 `imu.enabled` 为 true 时才需要 `numpy`。
- SDK 来源由 `config/hardware.yaml` 的 `sdk_paths` 钉住；导入后断言 `__file__`。
- 每次运行的实际 SDK 路径会写进运行日志。
- 硬件参数（端口、ID、标定、位姿、动作幅度）都放 `config/hardware.yaml`；
  缺配置时测试项应 `ctx.skip`，**不要猜**。

## 安全规则

1. 收尾**不要**失能机械臂；回零并保持使能交给最后的收尾项。
2. 急停类动作优先选重力中性关节（J1）。
3. 环境确认由上位机在**点击开始测试时统一提醒一次**（无人无障碍、机械臂固定、急停在手），测试项不要逐项重复。不可逆或破坏性动作（写 Flash、擦扇区、标零）仍需各自单独确认。
4. 长时间等待用 `ctx.sleep`，不要 `time.sleep`。
5. 回调必须幂等，且不能阻塞。

## 单独运行 / 调优

每个测试项文件本身就是可执行脚本，不依赖界面或运行器：

```bash
python items/arm/030_estop.py --fake           # 不碰硬件，检查骨架
python items/arm/030_estop.py --yes            # 真机，自动回答确认
python items/arm/030_estop.py --yes --set tail_eps=0.02
python items/arm/030_estop.py --run-dir /tmp/j2
```

- `ctx` 与界面里跑**完全一致**（判据合并、人工确认、安全回调、`ctx.run_dir`）。
- `--set` 只覆盖本项已声明的判据；未知键会告警。
- 默认运行目录 `logs/standalone/<时间>_<id>/`。
- `--info` 打印本项说明（`ITEM` 全部字段 + 文档字符串 + 当前判据）后退出。
- Ctrl-C / SIGTERM 会触发测试项注册的安全回调。

## 日志与说明

每个测试项必须同时具备：

- `ITEM["description"]`：界面与 `--info` 显示的一句话说明；
- 模块文档字符串：目的、动作、判据、安全注意（`--info` 会打印）；
- **判据核对日志**：每条判据都要打印「实测值 vs 门限 → PASS/FAIL」。

独立运行输出到 `logs/standalone/<时间>_<项>/`：

```text
console.log     完整人读日志（含说明、判据、每条 ctx 日志、结果）
events.jsonl    结构化事件（ts / level / text）
result.json     结果记录（清单、判据、data、时长、模式）
traces/         测试项自己写的采样/证据文件（如 J2 轨迹）
```

框架运行输出到 `logs/<日期>/<运行id>/`：

```text
run.json         本次运行记录
run_meta.json    环境快照：清单、判据、硬件配置、Python/平台、命令行
events.jsonl     全部结构化事件
console.log      子进程 stdout/stderr
items/NN_<项>.log  单项完整日志（开始/结束含 data、每条日志、进度）
traces/          测试项写的证据文件
```

单项日志由协议层统一生成，测试项只要 `ctx.log/info/warn/error` 就会进文件；
进度与结果 data 也会自动带上。

## 用运行器跑单个项

```bash
# 不碰硬件
PYTHONPATH=src python -m nexform_bench.runner.child \
  --run-id dev --log-dir /tmp/dev --items-dir items --fake \
  --items arm.estop

# 用假 SDK 跑完整逻辑（不短路）
NEXFORM_BENCH_SDK_PATHS=$PWD/tests/fakesdk \
NEXFORM_BENCH_HW_CONFIG=/tmp/hardware.yaml \
NEXFORM_BENCH_AUTO_CONFIRM=1 \
PYTHONPATH=src python -m nexform_bench.runner.child \
  --run-id dev --log-dir /tmp/dev --items-dir items \
  --items arm.estop --criteria-file /tmp/criteria.yaml
```

`NEXFORM_BENCH_AUTO_CONFIRM=1` 仅测试用：自动同意人工确认。

## 常见错误

- 在文件顶层 `import` 硬件 SDK 并连接设备 —— 发现阶段就会卡住。
- `run` 返回不支持的类型 —— 该项判失败，日志里有类型名。
- 停止时用 `time.sleep` —— 测试项无法及时放手。
- 在 items 里写死阈值 —— 现场改判据应走 `criteria.yaml`。
- 直接 `import litegrip` 而不走 `bench_hw` —— 可能落到本机的旧副本。
