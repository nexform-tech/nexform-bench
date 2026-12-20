# -*- coding: utf-8 -*-
"""方向检查的单弹窗：实时 URDF 模型位姿 + 判定按钮。

测试项在方向检查期间通过 ``direction_model`` 事件持续推送按实测关节角渲染的
PNG；窗口随动作实时刷新。停稳后测试项发 ``ask`` 事件，本窗启用判定按钮；
操作员点按钮后经回调把答案发回子进程，按钮重新置灰等待下一步动作。
整个方向检查只用这一个弹窗，测试项结束/中止时关闭。
"""
from __future__ import annotations

from typing import Callable, List, Optional

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QPixmap
from PyQt5.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)


class DirectionDialog(QDialog):
    def __init__(self, parent=None,
                 on_answer: Optional[Callable[[str, str], None]] = None):
        super().__init__(parent)
        self.setWindowTitle("方向检查｜URDF 模型（实时位姿）")
        self.setModal(False)
        self.setWindowFlags(Qt.Tool | Qt.WindowTitleHint
                            | Qt.WindowCloseButtonHint)
        self._on_answer = on_answer
        self._ask_id: Optional[str] = None
        self._choices: List[str] = []
        self._default: Optional[str] = None
        self._buttons = []

        lay = QVBoxLayout(self)
        self.label = QLabel("等待方向检查…")
        self.label.setWordWrap(True)
        lay.addWidget(self.label)
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignCenter)
        self.image.setMinimumSize(320, 240)
        lay.addWidget(self.image)
        self.question = QLabel("")
        self.question.setWordWrap(True)
        lay.addWidget(self.question)
        self._btn_row = QHBoxLayout()
        self._btn_row.addStretch(1)
        lay.addLayout(self._btn_row)

    # ── 模型位姿 ────────────────────────────────────────────────────────────
    def update_pose(self, path: str, text: str = "") -> None:
        if text:
            self.label.setText(text)
        if path:
            pix = QPixmap(path)
            if not pix.isNull():
                if pix.width() > 560 or pix.height() > 420:
                    pix = pix.scaled(560, 420, Qt.KeepAspectRatio,
                                     Qt.SmoothTransformation)
                self.image.setPixmap(pix)
                self.adjustSize()
        # 运动/更新期间按钮不可点，等停稳后的 ask 事件再启用
        self._ask_id = None
        self._set_buttons_enabled(False)
        self.question.setText("机械臂运动中，请对照真机观察运动方向…")

    # ── 判定按钮 ────────────────────────────────────────────────────────────
    def _rebuild_buttons(self, choices: List[str], default: Optional[str]) -> None:
        for btn in self._buttons:
            self._btn_row.removeWidget(btn)
            btn.deleteLater()
        self._buttons = []
        self._choices = list(choices)
        self._default = default
        for choice in choices:
            btn = QPushButton(choice)
            btn.clicked.connect(
                lambda _checked=False, c=choice: self._answer(c))
            self._btn_row.addWidget(btn)
            self._buttons.append(btn)
            if choice == default:
                btn.setDefault(True)

    def _set_buttons_enabled(self, enabled: bool) -> None:
        for btn in self._buttons:
            btn.setEnabled(bool(enabled))

    def set_choices(self, choices: List[str], default: Optional[str]) -> None:
        if list(choices) != self._choices:
            self._rebuild_buttons(list(choices), default)
        else:
            self._default = default
        self._set_buttons_enabled(False)

    def present_ask(self, ask_id: str, question: str, choices: List[str],
                    default: Optional[str]) -> None:
        if list(choices) != self._choices:
            self._rebuild_buttons(list(choices), default)
        self._default = default
        self._ask_id = str(ask_id)
        self.question.setText(question)
        self._set_buttons_enabled(True)
        for btn in self._buttons:
            if btn.text() == default:
                btn.setFocus()
                break

    def _answer(self, value: str) -> None:
        ask_id, self._ask_id = self._ask_id, None
        if ask_id is None:
            return
        self._set_buttons_enabled(False)
        self.question.setText(f"已选择：{value}，等待下一步动作…")
        if self._on_answer is not None:
            self._on_answer(ask_id, value)

    def closeEvent(self, event) -> None:       # noqa: N802
        if self._ask_id is not None:
            choice = ("中止检测" if "中止检测" in self._choices
                      else self._default)
            if choice is not None:
                self._answer(str(choice))
        super().closeEvent(event)
