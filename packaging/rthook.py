# -*- coding: utf-8 -*-
"""PyInstaller 运行时钩子：把 Qt 插件路径按绝对路径钉死。

安装目录可能含中文，Qt 自己解析 QLibraryInfo 时会把路径转成 "????"，
找不到 platform 插件。
"""
import os
import sys

_BASE = getattr(sys, "_MEIPASS",
                os.path.dirname(os.path.abspath(sys.executable)))
_PLUGINS = os.path.join(_BASE, "PyQt5", "Qt5", "plugins")
_PLATFORMS = os.path.join(_PLUGINS, "platforms")

if os.path.isdir(_PLATFORMS):
    os.environ.setdefault("QT_QPA_PLATFORM_PLUGIN_PATH", _PLATFORMS)
