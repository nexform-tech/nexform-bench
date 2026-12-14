# -*- coding: utf-8 -*-
"""激活服务配置 —— 内置默认值 + 可选的 `production.yaml` 覆盖。

产物默认使用 `activation.py` 里的 `EMBEDDED_CONTACT` / `EMBEDDED_DIAGNOSTICS`，
**不依赖任何外部配置文件**：冻结包缺 `config/production.yaml` 也能直接激活。
现场要换联系人/服务地址时，再把 `production.yaml` 放到可写目录，或用
`NEXFORM_BENCH_PRODUCTION_CONFIG` 显式指定；离线场景用
`lifecycle.activation.license_file`。

⚠ 显式指定的配置文件缺失 / 坏 YAML / 含占位符时仍然直接报错，不静默回退。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

from .activation import (
    ACTIVATION_PATH,
    CONSENT_TEXT_VERSION,
    EMBEDDED_CONTACT,
    EMBEDDED_DIAGNOSTICS,
    PRODUCTION_ACTIVATION_URL,
    ActivationError,
    validate_contact,
)

#: 覆盖配置文件路径的环境变量。
ENV_CONFIG = "NEXFORM_BENCH_PRODUCTION_CONFIG"

#: 模板里的占位符。任何联系人字段包含它 ⇒ 拒绝加载。
_PLACEHOLDER = "REPLACE_ME"

#: 联系人八项。与 `activation.validate_contact` 的规则表同序。
_CONTACT_KEYS = ("name", "phone", "organization", "wechatId", "email", "region",
                 "industry", "purpose")


class ProductionConfigError(Exception):
    """配置缺失 / YAML 坏 / 字段不合规。`str(e)` 直接可用于日志。"""


@dataclass(frozen=True)
class ProductionConfig:
    activation_url: str
    contact: Dict[str, str]
    consent_text_version: str
    diagnostics: Dict[str, str]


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
                "请先编辑 config/production.yaml")
    try:
        return validate_contact(contact)
    except ActivationError as exc:
        raise ProductionConfigError(f"activation.contact 不合规：{exc}") from None


def parse_production_config(data: Any) -> ProductionConfig:
    """YAML 解析结果 → `ProductionConfig`。纯函数。"""
    doc = _require_mapping(data, "配置文件顶层")
    activation = _require_mapping(doc.get("activation"), "activation 段")

    url = activation.get("url", PRODUCTION_ACTIVATION_URL)
    if not isinstance(url, str) or not url.strip().startswith("https://"):
        raise ProductionConfigError("activation.url 必须是 https:// 地址")

    consent = _require_mapping(activation.get("consent"), "activation.consent 段")
    if consent.get("granted") is not True:
        raise ProductionConfigError("activation.consent.granted 必须为 true")
    text_version = consent.get("text_version", CONSENT_TEXT_VERSION)
    if not isinstance(text_version, str) or not text_version.strip():
        raise ProductionConfigError("activation.consent.text_version 必须是非空文本")
    if text_version.strip() != CONSENT_TEXT_VERSION:
        raise ProductionConfigError(
            f"activation.consent.text_version={text_version.strip()!r} 与当前支持的 "
            f"{CONSENT_TEXT_VERSION!r} 不一致")

    contact = _check_contact(activation.get("contact"))

    diag_raw = activation.get("diagnostics")
    diag_raw = diag_raw if isinstance(diag_raw, dict) else {}
    diagnostics = {
        key: str(diag_raw.get(key) or "")[:64]
        for key in ("studio", "sdk", "firmware")
    }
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
    )


def embedded_production_config() -> ProductionConfig:
    """内置默认配置 —— 不读任何文件。"""
    return ProductionConfig(
        activation_url=PRODUCTION_ACTIVATION_URL,
        contact=validate_contact(dict(EMBEDDED_CONTACT)),
        consent_text_version=CONSENT_TEXT_VERSION,
        diagnostics=dict(EMBEDDED_DIAGNOSTICS),
    )


def _read_config_file(path: Path) -> ProductionConfig:
    if not path.is_file():
        raise ProductionConfigError(f"找不到激活配置文件 {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProductionConfigError(f"读不了配置文件 {path}：{exc}") from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ProductionConfigError(f"配置文件不是合法 YAML：{exc}") from None
    return parse_production_config(data)


def _field_config_file() -> Optional[Path]:
    """现场可写的覆盖文件；不存在返回 None（不是错误）。"""
    try:
        from .paths import writable_root
        path = Path(writable_root()) / "config" / "production.yaml"
    except Exception:                            # noqa: BLE001
        return None
    return path if path.is_file() else None


def load_production_config(path: Optional[Path] = None) -> ProductionConfig:
    """取激活配置。

    - `path` 显式给出 / 环境变量指定 / 现场覆盖文件存在 ⇒ 读那份文件；
    - 否则 ⇒ `embedded_production_config()`（随包内置，不依赖文件）。

    显式文件缺失、坏 YAML、字段不合规都抛 `ProductionConfigError`，
    消息可直接写日志。只读，无副作用。
    """
    if path is not None:
        return _read_config_file(Path(path))
    env = os.environ.get(ENV_CONFIG, "").strip()
    if env:
        return _read_config_file(Path(env).expanduser())
    fallback = _field_config_file()
    if fallback is not None:
        return _read_config_file(fallback)
    return embedded_production_config()
