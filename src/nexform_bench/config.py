# -*- coding: utf-8 -*-
"""配置加载：`config/bench.yaml` + 命令行覆盖。

所有相对路径都相对仓库根目录解析。配置项刻意保持扁平，测试项自己的判据
放在测试项文件里声明（`config/criteria.yaml` 只做现场覆盖）。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List

import yaml

from . import __version__
from .paths import data_root, writable_root

REPO_ROOT = data_root()

DEFAULT_CONFIG = REPO_ROOT / "config" / "bench.yaml"


def _abs(root: Path, value: Any) -> Path:
    path = Path(str(value)).expanduser()
    return path if path.is_absolute() else (root / path)


def _deep_merge(base: dict, overlay: dict) -> dict:
    out = dict(base)
    for key, value in (overlay or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


@dataclass
class Config:
    root: Path
    write_root: Path
    title: str
    profile: str
    fake: bool
    host_id: str
    product_model: str
    device_serial: str
    default_item_timeout_s: float
    items_dirs: List[Path]
    items_allow: List[str]
    disabled_items: List[str]
    logs_dir: Path
    outbox_dir: Path

    server_base_url: str
    server_timeout_s: float
    server_lock_url: bool
    server_default_test_item: str
    server_product_models: List[str]
    retry_base_s: float
    retry_max_s: float
    retry_jitter: float
    session_retry_attempts: int

    mock_autostart: bool
    mock_host: str
    mock_port: int
    mock_users_file: Path
    mock_upload_dir: Path

    firmware_version: str = "unknown"
    software_version_raw: str = ""

    def software_version(self) -> str:
        return str(self.software_version_raw or __version__)

    def mock_url(self) -> str:
        return f"http://{self.mock_host}:{self.mock_port}"


def load_config(path: str | os.PathLike | None = None,
                profile: str | None = None) -> Config:
    """读取 YAML 配置；文件不存在时用内置默认值。"""
    config_path = Path(path) if path else DEFAULT_CONFIG
    data: Dict[str, Any] = {}
    if config_path.is_file():
        with open(config_path, "r", encoding="utf-8") as fh:
            loaded = yaml.safe_load(fh) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"配置文件不是 YAML 映射：{config_path}")
        data = loaded

    app = data.get("app") or {}
    server = data.get("server") or {}
    mock = server.get("mock") or {}

    root = data_root()
    write_root = writable_root()
    cfg = Config(
        root=root,
        write_root=write_root,
        title=str(app.get("title") or "NexForm 出厂测试台"),
        profile=str(profile or app.get("profile") or "production"),
        fake=bool(app.get("fake", False)),
        host_id=str(app.get("host_id") or "bench-01"),
        product_model=str(app.get("product_model") or "LiteArm"),
        device_serial=str(app.get("device_serial") or "unknown"),
        default_item_timeout_s=float(app.get("default_item_timeout_s") or 600.0),
        items_dirs=[_abs(root, p) for p in (app.get("items_dirs") or ["items", "items_local"])],
        items_allow=[str(x) for x in (app.get("items_allow") or [])],
        disabled_items=[str(x) for x in (app.get("disabled_items") or [])],
        logs_dir=_abs(write_root, app.get("logs_dir") or "logs"),
        outbox_dir=_abs(write_root, app.get("outbox_dir") or "var/outbox"),
        server_base_url=str(server.get("base_url") or "https://test.nexform.tech"),
        server_timeout_s=float(server.get("timeout_s") or 15.0),
        server_lock_url=bool(server.get("lock_url", True)),
        server_default_test_item=str(server.get("default_test_item") or "bench.run"),
        server_product_models=[str(x) for x in (server.get("product_models") or [])],
        retry_base_s=float(server.get("retry_base_s") or 30.0),
        retry_max_s=float(server.get("retry_max_s") or 3600.0),
        retry_jitter=float(server.get("retry_jitter") or 0.2),
        session_retry_attempts=int(server.get("session_retry_attempts") or 3),
        mock_autostart=bool(mock.get("autostart", False)),
        mock_host=str(mock.get("host") or "127.0.0.1"),
        mock_port=int(mock.get("port") or 8765),
        mock_users_file=_abs(root, mock.get("users_file") or "server/users.json"),
        mock_upload_dir=_abs(write_root, mock.get("upload_dir") or "var/mock_uploads"),
        firmware_version=str(server.get("firmware_version") or "unknown"),
        software_version_raw=str(server.get("software_version") or ""),
    )
    env_server = os.environ.get("NEXFORM_BENCH_SERVER", "")
    if env_server:
        cfg.server_base_url = env_server.rstrip("/")
    return cfg


def use_local_mock(cfg: Config) -> None:
    """把配置指向进程内占位服务（fake 模式强制走这里）。"""
    cfg.server_base_url = cfg.mock_url()
    cfg.mock_autostart = True
    cfg.server_lock_url = False
