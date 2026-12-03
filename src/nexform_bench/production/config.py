# -*- coding: utf-8 -*-
"""产线服务配置（``config/production.yaml``）。

激活地址、预置注册信息、烧录/辨识工具路径都是部署相关参数。配置文件**不随
仓库提交**（``config/production.yaml`` 在 .gitignore 里），只提交
``production.yaml.example``；加载时拒绝 ``REPLACE_ME`` 占位符——宁可当场报错，
也不要拿假联系人去请求服务端。

``NEXFORM_BENCH_PRODUCTION_CONFIG`` 可覆盖配置路径。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

from .license import (
    ACTIVATION_PATH,
    CONSENT_TEXT_VERSION,
    PRODUCTION_ACTIVATION_URL,
    ActivationError,
    validate_contact,
)

from ..paths import data_root

ROOT = data_root()
ENV_CONFIG = "NEXFORM_BENCH_PRODUCTION_CONFIG"
DEFAULT_CONFIG_PATH = ROOT / "config" / "production.yaml"
EXAMPLE_CONFIG_PATH = ROOT / "config" / "production.yaml.example"
_PLACEHOLDER = "REPLACE_ME"
_CONTACT_KEYS = ("name", "phone", "organization", "wechatId", "email", "region",
                 "industry", "purpose")


class ProductionConfigError(Exception):
    """配置缺失 / YAML 坏 / 字段不合规。消息可直接写日志。"""


@dataclass(frozen=True)
class ProductionConfig:
    activation_url: str = PRODUCTION_ACTIVATION_URL
    contact: Dict[str, str] = field(default_factory=dict)
    consent_text_version: str = CONSENT_TEXT_VERSION
    diagnostics: Dict[str, str] = field(default_factory=dict)
    flash: Dict[str, Any] = field(default_factory=dict)
    identify: Dict[str, Any] = field(default_factory=dict)


def _require_mapping(value: Any, what: str) -> dict:
    if not isinstance(value, dict):
        raise ProductionConfigError(f"{what} 必须是键值表")
    return value


def _check_contact(raw: Any) -> Dict[str, str]:
    contact = _require_mapping(raw, "activation.contact")
    for key in _CONTACT_KEYS:
        value = contact.get(key, "")
        if isinstance(value, str) and _PLACEHOLDER in value:
            raise ProductionConfigError(
                f"activation.contact.{key} 还是模板占位符 {_PLACEHOLDER} —— "
                f"请先编辑 {DEFAULT_CONFIG_PATH.name}")
    try:
        return validate_contact(contact)
    except ActivationError as exc:
        raise ProductionConfigError(f"activation.contact 不合规：{exc}") from None


def parse_production_config(data: Any, *,
                            require_activation: bool = True) -> ProductionConfig:
    """YAML 解析结果 → :class:`ProductionConfig`。纯函数，便于测试。"""
    doc = _require_mapping(data, "配置文件顶层")
    flash = doc.get("flash")
    identify = doc.get("identify")
    if not require_activation or doc.get("activation") is None:
        # 烧录/辨识只需要 flash/identify 段，不能被尚未填好的激活联系人挡住。
        return ProductionConfig(
            flash=dict(flash) if isinstance(flash, dict) else {},
            identify=dict(identify) if isinstance(identify, dict) else {},
        )
    activation = _require_mapping(doc.get("activation"), "activation 段")

    url = activation.get("url", PRODUCTION_ACTIVATION_URL)
    if not isinstance(url, str) or not url.strip().startswith("https://"):
        raise ProductionConfigError("activation.url 必须是 https:// 地址")

    consent = activation.get("consent")
    consent = _require_mapping(consent if consent is not None else {},
                               "activation.consent 段")
    if consent.get("granted") is not True:
        raise ProductionConfigError("activation.consent.granted 必须为 true")
    text_version = consent.get("text_version", CONSENT_TEXT_VERSION)
    if not isinstance(text_version, str) or not text_version.strip():
        raise ProductionConfigError("activation.consent.text_version 必须是非空文本")
    if text_version.strip() != CONSENT_TEXT_VERSION:
        raise ProductionConfigError(
            f"activation.consent.text_version={text_version.strip()!r} 与上位机支持的 "
            f"{CONSENT_TEXT_VERSION!r} 不一致 —— 请改成 {CONSENT_TEXT_VERSION}")

    contact: Dict[str, str] = {}
    if activation.get("contact") is not None:
        contact = _check_contact(activation.get("contact"))

    diag_raw = activation.get("diagnostics")
    diag_raw = diag_raw if isinstance(diag_raw, dict) else {}
    diagnostics = {
        key: str(diag_raw.get(key) or "")[:64]
        for key in ("studio", "sdk", "firmware")
    }
    diagnostics.setdefault("studio", "nexform-bench")
    if not diagnostics["studio"]:
        diagnostics["studio"] = "nexform-bench"
    if not diagnostics["sdk"]:
        diagnostics["sdk"] = "litearm-python"

    base_url = url.strip().rstrip("/")
    if base_url.endswith(ACTIVATION_PATH):
        base_url = base_url[:-len(ACTIVATION_PATH)].rstrip("/")

    return ProductionConfig(
        activation_url=base_url,
        contact=contact,
        consent_text_version=text_version.strip(),
        diagnostics=diagnostics,
        flash=dict(flash) if isinstance(flash, dict) else {},
        identify=dict(identify) if isinstance(identify, dict) else {},
    )


def default_config_path() -> Path:
    raw = os.environ.get(ENV_CONFIG, "").strip()
    return Path(raw).expanduser() if raw else DEFAULT_CONFIG_PATH


def load_tool_config(ctx=None) -> ProductionConfig:
    """烧录/辨识用的配置：没有文件就用默认值，文件坏了告警后仍用默认值。"""
    path = default_config_path()
    if not path.is_file():
        return ProductionConfig()
    try:
        return load_production_config(path, require_activation=False)
    except ProductionConfigError as exc:
        if ctx is not None:
            ctx.warn(f"产线配置不可用：{exc}；使用默认值")
        return ProductionConfig()


def load_production_config(path: Optional[Path] = None, *,
                           require_activation: bool = True) -> ProductionConfig:
    """读配置并校验；缺文件/坏 YAML/字段不合规都抛 ``ProductionConfigError``。"""
    path = Path(path) if path is not None else default_config_path()
    if not path.is_file():
        raise ProductionConfigError(
            f"找不到产线配置文件 {path} —— 请复制 "
            f"{EXAMPLE_CONFIG_PATH.name} 为 {DEFAULT_CONFIG_PATH.name} 并填写联系人信息")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProductionConfigError(f"读不了配置文件 {path}：{exc}") from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ProductionConfigError(f"配置文件不是合法 YAML：{exc}") from None
    return parse_production_config(data,
                                   require_activation=require_activation)
