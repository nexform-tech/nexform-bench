# -*- coding: utf-8 -*-
"""烧录 / 辨识的可选默认配置（``config/production.yaml``）。

这是部署相关的工具路径与烧录参数，**不随仓库提交**：只提交
``production.yaml.example``，真实文件在 .gitignore 里。没有配置文件时全部走
测试项判据的默认值；文件坏了只告警，不阻断。

``NEXFORM_BENCH_PRODUCTION_CONFIG`` 可覆盖配置路径。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict

import yaml

from nexform_bench.paths import data_root

ROOT = data_root()
ENV_CONFIG = "NEXFORM_BENCH_PRODUCTION_CONFIG"
DEFAULT_CONFIG_PATH = ROOT / "config" / "production.yaml"
EXAMPLE_CONFIG_PATH = ROOT / "config" / "production.yaml.example"


class ProductionConfigError(Exception):
    """配置文件不是合法 YAML / 顶层不是键值表。消息可直接写日志。"""


@dataclass(frozen=True)
class ProductionConfig:
    flash: Dict[str, Any] = field(default_factory=dict)
    identify: Dict[str, Any] = field(default_factory=dict)


def _require_mapping(value: Any, what: str) -> dict:
    if not isinstance(value, dict):
        raise ProductionConfigError(f"{what} 必须是键值表")
    return value


def parse_production_config(data: Any) -> ProductionConfig:
    """YAML 解析结果 → :class:`ProductionConfig`。纯函数，便于测试。"""
    doc = _require_mapping(data, "配置文件顶层")
    flash = doc.get("flash")
    identify = doc.get("identify")
    return ProductionConfig(
        flash=dict(flash) if isinstance(flash, dict) else {},
        identify=dict(identify) if isinstance(identify, dict) else {},
    )


def default_config_path() -> Path:
    raw = os.environ.get(ENV_CONFIG, "").strip()
    return Path(raw).expanduser() if raw else DEFAULT_CONFIG_PATH


def load_production_config(path: Path) -> ProductionConfig:
    """读配置并解析；缺文件 / 坏 YAML / 顶层不是映射都抛异常。"""
    path = Path(path)
    if not path.is_file():
        raise ProductionConfigError(
            f"找不到产线配置文件 {path} —— 请复制 "
            f"{EXAMPLE_CONFIG_PATH.name} 为 {DEFAULT_CONFIG_PATH.name}")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProductionConfigError(f"读不了配置文件 {path}：{exc}") from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ProductionConfigError(f"配置文件不是合法 YAML：{exc}") from None
    return parse_production_config(data)


def load_tool_config(ctx=None) -> ProductionConfig:
    """烧录/辨识用的配置：没有文件就用默认值，文件坏了告警后仍用默认值。"""
    path = default_config_path()
    if not path.is_file():
        return ProductionConfig()
    try:
        return load_production_config(path)
    except ProductionConfigError as exc:
        if ctx is not None:
            ctx.warn(f"产线配置不可用：{exc}；使用默认值")
        return ProductionConfig()
