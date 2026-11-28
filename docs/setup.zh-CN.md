[English](setup.md) | 简体中文

本文说明如何在开发环境安装并验证 NexForm Bench 脚手架。

# 安装与验证

## 前置条件

- Python 3.12（与 CI 一致）；包本身支持 Python 3.10 及以上。
- Git。
- 只有运行 PyQt5 上位机时才需要桌面会话；脚手架测试是无头的。

## 1. 安装依赖

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -e ".[test]"
```

## 2. 验证

```bash
pytest
ruff check .
```

预期结果：冒烟测试通过，`ruff` 无报错。

## 3. 运行上位机

PyQt5 上位机与测试项运行器尚未实现。重写落地后，本节会补上真实入口。

## 排障

**PyQt5 安装失败**

使用 Python 3.12 和干净的虚拟环境。PyQt5 5.15.11 为受支持的 CPython 版本提供
wheel；源码编译需要 Qt 开发头文件，而本脚手架不需要源码编译。
