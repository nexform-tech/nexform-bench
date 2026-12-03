# -*- coding: utf-8 -*-
"""运行期目录：源码运行 vs PyInstaller 冻结。

- **数据根**（只读）：`config/`、`items/`、`assets/`、`server/`、`sdk/`。
  源码运行时是仓库根；冻结后是 PyInstaller 的 `sys._MEIPASS`。
- **可写根**：`logs/`、`var/`。源码运行时是仓库根；冻结后优先 exe 所在目录，
  不可写时回退到 `~/.local/share/nexform-bench`。

`NEXFORM_BENCH_ROOT` / `NEXFORM_BENCH_DATA` 可显式覆盖两者（多工位/测试）。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import List

ENV_ROOT = "NEXFORM_BENCH_ROOT"
ENV_DATA = "NEXFORM_BENCH_DATA"

#: 随包内置的 SDK 目录名（`sdk/<name>/src`）。
SDK_PACKAGES = ("litearm-python", "litegrip-python", "linkerbot-python-sdk")


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _env_path(name: str) -> Path | None:
    raw = os.environ.get(name, "").strip()
    return Path(raw).expanduser().resolve() if raw else None


def data_root() -> Path:
    """只读数据根：配置、测试项、轨迹、内置 SDK。"""
    override = _env_path(ENV_ROOT)
    if override is not None:
        return override
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            return Path(meipass).resolve()
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def writable_root() -> Path:
    """可写根：日志与上传队列。"""
    override = _env_path(ENV_DATA)
    if override is not None:
        override.mkdir(parents=True, exist_ok=True)
        return override
    if not is_frozen():
        return Path(__file__).resolve().parents[2]
    base = Path(sys.executable).resolve().parent
    try:
        fd, probe = tempfile.mkstemp(prefix=".nexform-write-", dir=str(base))
        os.close(fd)
        os.unlink(probe)
        return base
    except OSError:
        fallback = Path.home() / ".local" / "share" / "nexform-bench"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def bundled_sdk_roots() -> List[Path]:
    """随包内置的 SDK 源码目录（存在才算）。"""
    base = data_root() / "sdk"
    roots: List[Path] = []
    for name in SDK_PACKAGES:
        path = base / name / "src"
        if path.is_dir():
            roots.append(path)
    return roots
