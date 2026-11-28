[English](README.md) | 简体中文

NexForm Bench 是 NexForm 产品体系的出厂测试台。操作员登录后对电机、整臂和末端执行器执行测试项，结果写入本地台账与每次运行的日志，并上传到产线服务端。每个测试项都是一个独立的 Python 程序，因此新增、替换或调整测试项不需要重新构建上位机。

# NexForm Bench

本仓库是对 [`litearm-production-host`](https://github.com/nexform-tech/litearm-production-host) 的干净重写。旧仓库只作为行为参考，不复制其代码。

## 功能

- 登录与操作员身份。
- 台账：每次运行一条记录，包含操作员、工位、设备序列号、测试项、结论与时间。
- 测试流水：可选择、可排序的测试项，结果为通过 / 失败 / 中止。
- 日志：每次运行的 stdout/stderr 与结构化 JSONL 事件，本地保留。
- 可插拔测试项：每个测试项是一个 Python 程序 + 小清单；运行器负责发现、执行并收集结果。
- 上传：台账与日志异步上传到 `litearm-production-server`；本地优先，断网不丢记录。

## 安装

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -e ".[test]"
```

## 用法

PyQt5 上位机与测试项运行器仍在搭建中。初始脚手架包含 Python 包、冒烟测试与仓库标准。

```bash
pytest
```

## 文档

- [文档索引](docs/index.zh-CN.md)
- [架构](docs/architecture.zh-CN.md)
- [安装与验证](docs/setup.zh-CN.md)

## 许可证

NexForm 内部仓库，不对外分发。
