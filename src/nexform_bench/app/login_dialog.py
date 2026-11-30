# -*- coding: utf-8 -*-
"""登录框：用户名/密码 → 占位认证服务。登录成功后才创建主窗口。"""
from __future__ import annotations

from PyQt5.QtWidgets import (
    QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout,
)

from ..server.client import ApiError


class LoginDialog(QDialog):
    def __init__(self, client, cfg, parent=None):
        super().__init__(parent)
        self.client = client
        self.cfg = cfg
        self.session = None

        self.setWindowTitle(f"{cfg.title} · 登录")
        self.setModal(True)
        self.resize(420, 230)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 18, 18, 18)
        outer.setSpacing(10)

        title = QLabel("NexForm 出厂测试台")
        title.setStyleSheet("font-size: 17px; font-weight: bold;")
        outer.addWidget(title)

        form = QFormLayout()
        form.setSpacing(8)

        self.ed_server = QLineEdit(client.base_url)
        self.ed_server.setToolTip("产线服务器地址（/api/v1）")
        if getattr(cfg, "server_lock_url", True):
            self.ed_server.setReadOnly(True)
            self.ed_server.setEnabled(False)
        form.addRow("服务器", self.ed_server)

        self.ed_user = QLineEdit()
        self.ed_user.setPlaceholderText("用户名")
        form.addRow("用户名", self.ed_user)

        self.ed_pass = QLineEdit()
        self.ed_pass.setPlaceholderText("密码")
        self.ed_pass.setEchoMode(QLineEdit.Password)
        form.addRow("密码", self.ed_pass)

        outer.addLayout(form)

        self.lbl_msg = QLabel("")
        self.lbl_msg.setWordWrap(True)
        self.lbl_msg.setStyleSheet("color:#c0392b;")
        outer.addWidget(self.lbl_msg)

        if getattr(cfg, "mock_autostart", False):
            hint = QLabel("本地占位账号：tester / litearm123（或 admin / admin123）")
            hint.setStyleSheet("color:#888; font-size: 10px;")
            outer.addWidget(hint)

        row = QHBoxLayout()
        row.addStretch(1)
        self.btn_cancel = QPushButton("退出")
        self.btn_login = QPushButton("登录")
        self.btn_login.setDefault(True)
        self.btn_login.clicked.connect(self._do_login)
        self.btn_cancel.clicked.connect(self.reject)
        row.addWidget(self.btn_cancel)
        row.addWidget(self.btn_login)
        outer.addLayout(row)

        self.ed_pass.returnPressed.connect(self._do_login)

    @staticmethod
    def _error_text(exc: "ApiError") -> str:
        if exc.code == 423:
            base = "账号已被锁定"
        elif exc.code == 429:
            base = "尝试过于频繁，请稍后再试"
        elif exc.code in (401, 403):
            base = "登录失败：用户名/密码错误，或账号不可用"
        elif exc.code == 0:
            base = "无法连接产线服务器"
        else:
            return str(exc)
        if exc.retry_after:
            base += f"（约 {int(exc.retry_after)} 秒后重试）"
        return f"{base}：{exc}"

    def _set_busy(self, busy: bool) -> None:
        locked = bool(getattr(self.cfg, "server_lock_url", True))
        self.ed_server.setEnabled(not busy and not locked)
        for w in (self.ed_user, self.ed_pass,
                  self.btn_login, self.btn_cancel):
            w.setEnabled(not busy)

    def _do_login(self) -> None:
        user = self.ed_user.text().strip()
        password = self.ed_pass.text()
        server = self.ed_server.text().strip()
        if not user or not password:
            self.lbl_msg.setText("请输入用户名和密码。")
            return
        if server:
            self.client.base_url = server.rstrip("/")
        self.lbl_msg.setText("正在登录…")
        self.lbl_msg.setStyleSheet("color:#444;")
        self._set_busy(True)
        # 认证只在本地/短超时，同步调用足够；避免额外线程带来的生命周期问题。
        try:
            self.session = self.client.login(user, password)
        except ApiError as exc:
            self.lbl_msg.setStyleSheet("color:#c0392b;")
            self.lbl_msg.setText(self._error_text(exc))
            self.session = None
            self._set_busy(False)
            return
        except Exception as exc:                # noqa: BLE001
            self.lbl_msg.setStyleSheet("color:#c0392b;")
            self.lbl_msg.setText(f"登录失败：{exc.__class__.__name__}: {exc}")
            self.session = None
            self._set_busy(False)
            return
        self.accept()
