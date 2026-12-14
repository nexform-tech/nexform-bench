# -*- coding: utf-8 -*-
"""激活服务配置（`production.yaml`）——纯数据 + 一条无副作用的解析函数。

随包只带 `production.yaml.example`（全是 `REPLACE_ME` 占位符）。现场复制成
`production.yaml` 并填写联系人后才能走云端激活；离线场景用
`lifecycle.activation.license_file`，完全不需要这份配置。

⚠ 加载时**拒绝占位符**：宁可直接报错，也不拿假信息去请求服务端。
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


def default_config_path() -> Path:
    """现场可写的配置优先于随包只读副本。

    源码运行时两者是同一个仓库根；冻结后 `_MEIPASS` 每次启动都会重新解包，
    现场应把 `production.yaml` 放在可执行文件旁（`writable_root`），而不是包里。
    """
    raw = os.environ.get(ENV_CONFIG, "").strip()
    if raw:
        return Path(raw).expanduser()
    try:
        from .paths import writable_root
        writable = Path(writable_root()) / "config" / "production.yaml"
        if writable.is_file():
            return writable
    except Exception:                            # noqa: BLE001
        pass
    try:
        from .paths import data_root
        root = data_root()
    except Exception:                            # noqa: BLE001
        root = Path(__file__).resolve().parents[2]
    return root / "config" / "production.yaml"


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


def load_production_config(path: Optional[Path] = None) -> ProductionConfig:
    """读 `production.yaml` 并校验；缺失/坏 YAML/字段不合规都抛
    `ProductionConfigError`，消息可直接写日志。只读，无副作用。"""
    path = Path(path) if path is not None else default_config_path()
    if not path.is_file():
        raise ProductionConfigError(
            f"找不到激活配置文件 {path} —— 请把 config/production.yaml.example "
            f"复制为 config/production.yaml 并填写联系人；离线可用 "
            f"lifecycle.activation.license_file")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProductionConfigError(f"读不了配置文件 {path}：{exc}") from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ProductionConfigError(f"配置文件不是合法 YAML：{exc}") from None
    return parse_production_config(data)
