[English](index.md) | 简体中文

本目录记录 NexForm Bench 的文档，面向产线操作员与集成开发者。

# 文档

## 从这里开始

- [安装与验证](setup.zh-CN.md)：安装、`--check`、运行方式、真机联调顺序。
- [架构](architecture.zh-CN.md)：组件、数据流、进程与安全、日志布局。

- [移植映射](port-map.zh-CN.md)：源脚本 → 本仓库测试项，含差异与未移植项。

## 任务

- [编写测试项](item-authoring.zh-CN.md)：一项一个 `.py`，`ITEM` 清单、`ctx` API、判据、硬件会话、调试方法。
- [产线工具](production-tools.zh-CN.md)：激活、擦除激活、烧录固件、参数辨识。
- [发布与打包](release.zh-CN.md)：tag、GitHub Release 与 sdist/wheel 构建。
- 运行测试：登录 → 勾选 → 调顺序 → 开始；运行历史可按日期/测试项/脚本过滤。

## 参考

- [仓库 README](../README.zh-CN.md)
- [硬件配置](../config/hardware.yaml)
- [测试项目录](../items/)
