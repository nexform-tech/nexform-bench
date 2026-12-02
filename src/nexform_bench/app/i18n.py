# -*- coding: utf-8 -*-
"""Qt 标准控件中文化。

自绘文字本来就是中文，但 `QMessageBox` / `QInputDialog` / `QFileDialog` 的
「OK / Cancel / Yes / No」来自 Qt 自带翻译；不装 `qtbase_zh_CN.qm` 就是英文。
"""
from __future__ import annotations


def install_qt_zh(app) -> list:
    """给 `QApplication` 装 Qt 中文翻译；返回已安装的 translator（调用方需保活）。

    找不到翻译文件时返回空列表，界面照常运行（只是标准按钮仍是英文）。
    """
    from PyQt5.QtCore import QLibraryInfo, QTranslator

    path = QLibraryInfo.location(QLibraryInfo.TranslationsPath)
    keep = []
    for name in ("qtbase_zh_CN", "qt_zh_CN"):
        tr = QTranslator(app)
        if tr.load(name, path):
            app.installTranslator(tr)
            keep.append(tr)
    app._qt_zh_translators = keep
    return keep
