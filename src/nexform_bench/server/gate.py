# -*- coding: utf-8 -*-
"""测试会话闸门：第一个测试步骤前必须成功创建会话，否则阻止开始。

开始前还会查询后端的产品型号目录（`GET /api/v1/product-models`）。新后端的
目录默认是空的，上传会以 `422 PRODUCT_MODEL_UNKNOWN` 永久失败；在这里提前
发现就能点名让管理员补型号，而不是让整轮测试白跑。
"""
from __future__ import annotations

import time
import uuid

from PyQt5.QtCore import QThread, pyqtSignal

from .client import ApiError


def product_model_error(expected: str, names: list[str]) -> str:
    available = "、".join(sorted(names)) if names else "（空）"
    return (
        f"产品型号「{expected}」不在后端启用的型号目录中。\n"
        "请管理员在 /admin/models 添加完全相同的名称（大小写、空格一致）"
        f"后再开始测试。\n当前启用：{available}")


class SessionGate(QThread):
    sig_ready = pyqtSignal(object)            # TestSession
    sig_failed = pyqtSignal(str, str)         # (message, kind)
    sig_note = pyqtSignal(str)                # 预检未能执行时的提示（不阻止开始）

    def __init__(self, client, cfg, login_token: str, test_item: str,
                 product_model: str = "", parent=None):
        super().__init__(parent)
        self.client = client
        self.cfg = cfg
        self.login_token = str(login_token or "")
        self.test_item = str(test_item)
        self.product_model = str(product_model or "")

    def _sleep(self, seconds: float) -> bool:
        """可中断的等待；返回 False 表示已请求中断（窗口关闭）。"""
        end = time.monotonic() + max(0.0, float(seconds))
        while time.monotonic() < end:
            if self.isInterruptionRequested():
                return False
            time.sleep(min(0.1, end - time.monotonic()))
        return not self.isInterruptionRequested()

    def run(self) -> None:
        if not self._check_product_model():
            return
        attempts = max(1, int(self.cfg.session_retry_attempts))
        client_session_id = str(uuid.uuid4())
        retried_conflict = False
        for i in range(attempts):
            if self.isInterruptionRequested():
                return
            try:
                sess = self.client.create_test_session(
                    self.login_token, client_session_id,
                    self.cfg.host_id, self.test_item)
            except ApiError as exc:
                if exc.kind == "auth" or exc.code == 401:
                    self.sig_failed.emit(
                        "登录已过期或已失效，请重启上位机重新登录。", "auth")
                    return
                if exc.code == 409 and not retried_conflict:
                    client_session_id = str(uuid.uuid4())
                    retried_conflict = True
                    continue
                if exc.kind == "retryable" and i < attempts - 1:
                    wait = exc.retry_after or min(8.0, float(2 ** i))
                    if not self._sleep(max(1.0, float(wait))):
                        return
                    continue
                self.sig_failed.emit(str(exc), exc.kind)
                return
            except Exception as exc:             # noqa: BLE001
                if i < attempts - 1:
                    if not self._sleep(min(8.0, float(2 ** i))):
                        return
                    continue
                self.sig_failed.emit(
                    f"创建测试会话失败：{exc.__class__.__name__}: {exc}",
                    "retryable")
                return
            if self.isInterruptionRequested():
                return
            self.sig_ready.emit(sess)
            return

    # ── 产品型号预检 ────────────────────────────────────────────────────────
    def _check_product_model(self) -> bool:
        """返回 False 表示已发出 `sig_failed`，不应再创建会话。"""
        if not self.product_model:
            return True
        fetch = getattr(self.client, "product_models", None)
        if not callable(fetch):
            return True
        try:
            names = fetch(self.login_token)
        except ApiError as exc:
            # 404 = 旧版服务端没有目录端点；401 由建会话时给出准确提示。
            if exc.code not in (401, 404):
                self.sig_note.emit(f"无法读取产品型号目录，跳过预检：{exc}")
            return True
        except Exception as exc:                 # noqa: BLE001 —— 预检是提示性的
            self.sig_note.emit(
                f"无法读取产品型号目录，跳过预检：{exc.__class__.__name__}: {exc}")
            return True
        if names is None:
            self.sig_note.emit("后端未返回产品型号列表，跳过预检。")
            return True
        if self.product_model in names:
            return True
        self.sig_failed.emit(
            product_model_error(self.product_model, names), "permanent")
        return False
