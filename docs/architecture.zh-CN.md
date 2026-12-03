[English](architecture.md) | 简体中文

本文描述 NexForm Bench 的架构，面向产线操作员与集成开发者。

# 架构

## 背景

NexForm Bench 是 NexForm 产品体系的出厂测试台。它让操作员登录、选择并排序测试项、执行，
把每次运行写入本地台账与日志，并上传到 `litearm-production-server`。
它**不拥有**硬件协议或测试逻辑；这些属于各个测试项。

测试台必须在服务端离线时仍能工作，并且新增或替换测试项时不需要修改上位机。

## 组件

| 组件 | 职责 | 依赖 |
| --- | --- | --- |
| PyQt5 上位机 `app/` | 登录、测试项勾选与排序、进度、日志、运行历史、上传队列、急停 | PyQt5 |
| 运行器子进程 `runner/child.py` | 发现清单、按序执行、单项超时、收集事件、安全回调 | Python subprocess |
| 测试项契约 `runner/manifest.py` | 一个 `.py` + `ITEM` 字典 + `run(ctx)` | 无 |
| 测试项 `items/**` | 全部测试逻辑与硬件操作 | litearm / litegrip / LinkerHand SDK |
| 硬件会话 `items/_common/bench_hw.py` | 钉住 SDK、打开/关闭会话、注册安全回调、运行中采样 `arm_state` | 三个 SDK |
| 产线测试项 `items/service/` + `items/_common/production/` | 激活、擦除激活（DFU）、烧录固件（pyocd）、参数辨识；`service.*` 测试项（默认未启用） | litearm、pyusb、pyocd、外部工具链 |
| 故障页 `app/fault_page.py` | 逐轴故障原因/处置、事件历史、清故障/复位/只读读取 | PyQt5、`maintenance.py` |
| 台账与日志 `ledger/store.py` | `run.json` / `events.jsonl` / 单项日志 / `index.jsonl` | 本地磁盘 |
| 服务端客户端 `server/` | 登录、建测试会话、multipart 上传、outbox 重试、GET 对账 | `litearm-production-server` API |
| 本机占位服务 `mock_auth_server.py` | 离线联调用 `/api/v1` | 标准库 |

## 数据流

1. 操作员登录，主界面在**独立子进程**里发现测试项清单（上位机不导入测试项代码）。
2. 操作员在当前目录 Tab 页（一个脚本目录一个 Tab）里勾选、排序，点「开始测试」；只运行该页勾选的项。
3. 上位机创建测试会话，然后启动一个运行器子进程。
4. 子进程按顺序执行；每条事件同时写入 `events.jsonl`、单项日志和 stdout 协议流。
   机械臂会话还会定期发 `arm_state`（模式/使能/断轴位图/故障原因），驱动底部「故障」页；
   运行时上位机不碰 CDC，空闲时才用「读取一次」只读连一次。
5. 人工确认通过 `ask` 事件发到界面，界面向子进程回 `answer`。
6. 运行结束，上位机写 `run.json`、追加 `index.jsonl`，把 `events.jsonl` 压缩后放进上传队列。
7. 上传线程异步发送；失败的条目留在 outbox，按退避重试。

两个 ID 刻意分开：`run_id`（时间戳 + 随机 hex）只做本地日志目录名；
`client_log_id` 是 UUID，同时作为服务端 `clientLogId`、outbox 文件名与
`Idempotency-Key`。服务端要求 UUID，两者绝不能混用。旧版本写入的
非 UUID outbox 条目会在启动时自动迁移。

产线操作（激活、擦除激活、烧录、辨识）实现在 `items/_common/production/`，
以 `service.*` 测试项为入口，走同一条流程（运行记录、日志、上传）。

## 进程与安全

- **每次运行一个子进程**：测试项崩溃不会带走界面和已落盘的记录；单项异常只标失败并继续。
- **超时/停止/急停**：立即在控制线程调用测试项注册的安全回调，然后中止整轮（不继续跑）。
- **安全回调可能被调用多次**，必须幂等；晚注册的回调也会收到已发生的停止原因。
- **收尾不失能机械臂**：失能会漂出软限位甚至自由下坠；回零并保持使能是收尾项的职责。
- **急停默认在 J1（重力中性）**上做，避免自由下坠。
- **每轮只做一次环境确认**：点击开始测试时统一提醒无人无障碍、机械臂固定、
  急停在手；测试项只对不可逆动作单独确认。

## 测试项契约

- 顶层 `ITEM`：`id` / `title` / 可选 `domain` / `order` / `requires` /
  `timeout_s` / `test_item` / `criteria` / `description`。
- `run(ctx)`：返回 `ItemResult`（`ctx.pass_` / `ctx.fail` / `ctx.skip`），或抛异常。
- `ctx` 提供：日志、进度、人工确认、可中断等待、判据读取、跨项产物、安全回调。
- **禁止**：顶层碰硬件、import PyQt5、在收尾时失能机械臂。

完整说明见 [测试项编写](item-authoring.zh-CN.md)。

## 日志与台账

```text
logs/<日期>/<运行id>/
  run.json       本次运行记录（原子写）
  events.jsonl   结构化事件（ts / item / script）
  console.log    测试项 stdout/stderr
  items/NN_<测试项>.log
logs/index.jsonl 总索引（日期 / 运行 / 操作员 / 测试项 / 脚本 / 结论）
```

日志条目自带脚本绝对路径，可按「哪天、哪次、哪个脚本」定位。

## 边界

- 本仓库负责上位机、运行器、台账/日志、登录客户端与上传。
- 测试逻辑与硬件 SDK 属于测试项；上位机只依赖契约。
- `litearm-production-server` 负责服务端 API 与长期存储。
- 旧 `litearm-production-host` 只是行为参考，不是依赖。

## 决策

- 干净重写：不复制旧仓代码，只复用行为与验收。
- 一项一文件：新增/替换测试项不改上位机。
- 本地优先：断网不丢记录，上传异步可重试。
- SDK 钉路径并断言 `__file__`：本机存在同名包的旧副本，裸 `import` 会走错。
- PyQt5 桌面端：匹配现有操作员流程与离线部署。
