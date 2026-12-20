# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 配置：NexForm Bench 独立二进制（onefile）。

由 `packaging/build.py` 调用；版本/产物命名都在那个脚本里。

产物布局（onefile，运行期解包到 `sys._MEIPASS`）：

  _MEIPASS/config/...        配置
  _MEIPASS/items/...         测试项与 _common
  _MEIPASS/assets/...        轨迹
  _MEIPASS/sdk/...           内置的 litearm 源码
  _MEIPASS/server/users.json mock 账号表
  _MEIPASS/docs/...          文档

运行期写入（logs/var）落在 exe 旁，由 `nexform_bench.paths` 决定。
"""
import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_all, collect_dynamic_libs, collect_submodules,
)

ROOT = Path(SPECPATH).resolve().parent  # 仓库根（spec 在 packaging/）
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

APP_NAME = "nexform-bench"
_SKIP_DIRS = {"__pycache__", ".git", ".pytest_cache", "logs", "var",
              "dist", "build", "node_modules"}


def _tree(src: Path, dst: str, *, skip_names=()):
    """逐文件收集目录，跳过缓存与运行期产物。"""
    out = []
    if not src.is_dir():
        return out
    for path in sorted(src.rglob("*")):
        if path.is_dir():
            continue
        rel = path.relative_to(src)
        if any(part in _SKIP_DIRS for part in rel.parts):
            continue
        if path.name in skip_names:
            continue
        if path.suffix in (".pyc", ".pyo"):
            continue
        out.append((str(path), str(Path(dst) / rel.parent).replace("\\", "/")))
    return out


LITEARM_SDK = Path(os.environ.get("NEXFORM_BENCH_SDK_LITEARM")
                   or ROOT / "sdk" / "litearm-python" / "src" / "litearm")
SDK_VERSIONS = os.environ.get("NEXFORM_BENCH_SDK_VERSIONS", "")

datas = []
datas += _tree(ROOT / "items", "items")
datas += _tree(ROOT / "tools" / "activation", "tools/activation")
datas += _tree(ROOT / "assets", "assets")
datas += _tree(LITEARM_SDK, "sdk/litearm-python/src/litearm")
if (ROOT / "sdk" / "README.md").is_file():
    datas.append((str(ROOT / "sdk" / "README.md"), "sdk"))
if SDK_VERSIONS and Path(SDK_VERSIONS).is_file():
    datas.append((str(SDK_VERSIONS), "sdk"))
datas += _tree(ROOT / "docs", "docs")
datas.append((str(ROOT / "server" / "users.json"), "server"))
for name in ("bench.yaml", "hardware.yaml", "criteria.yaml",
             "production.yaml", "production.yaml.example"):
    path = ROOT / "config" / name
    if path.is_file():
        datas.append((str(path), "config"))
for name in ("README.md", "README.zh-CN.md"):
    path = ROOT / name
    if path.is_file():
        datas.append((str(path), "."))

hiddenimports = ["yaml", "numpy"]
hiddenimports += collect_submodules("serial")
# DFU 擦除：pyusb 动态 import 后端，libusb-package 自带 libusb 共享库。
hiddenimports += ["usb", "usb.core", "usb.util", "usb.backend.libusb1",
                  "libusb_package"]

excludes = [
    "tkinter",
    "matplotlib",
    "scipy",
    "pydantic",
    "openpyxl",
    "pytest",
    "IPython",
    "PyQt5.QtWebEngineWidgets",
    "PyQt5.QtWebEngineCore",
    "PyQt5.QtWebChannel",
    "PyQt5.QtMultimedia",
    "PyQt5.QtMultimediaWidgets",
    "PyQt5.QtBluetooth",
    "PyQt5.QtNfc",
    "PyQt5.QtLocation",
    "PyQt5.QtPositioning",
    "PyQt5.QtSerialPort",
    "PyQt5.QtSql",
    "PyQt5.QtTest",
    "PyQt5.QtXmlPatterns",
]

binaries = []
try:
    binaries += collect_dynamic_libs("libusb_package")
except Exception:                                # noqa: BLE001 —— 没装就用系统 libusb
    pass

# 方向检查弹窗的 URDF 模型图：mujoco 在测试项里延迟 import（不在静态分析
# 图里），必须显式收集；glfw 是它的离屏渲染（MUJOCO_GL=glfw）后端。
for _pkg in ("mujoco", "glfw"):
    try:
        _d, _b, _h = collect_all(_pkg)
    except Exception:                            # noqa: BLE001 —— 没装就降级纯文字
        continue
    datas += _d
    binaries += _b
    hiddenimports += _h
# mujoco.rendering 没有 __init__.py（namespace 包），collect_submodules 会漏。
hiddenimports += [
    "mujoco.rendering.classic.renderer",
    "mujoco.rendering.classic.gl_context",
    "mujoco.glfw",
    "glfw",
]

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(SRC)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(Path(SPECPATH) / "rthook.py")],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=APP_NAME,
    debug=False,
    strip=False,
    upx=False,
    console=True,
)
