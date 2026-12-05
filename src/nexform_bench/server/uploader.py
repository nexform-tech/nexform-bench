# -*- coding: utf-8 -*-
"""后台上传线程：每 ``retry_s`` 秒把 pending/ 里的条目传一遍。

上传前现建测试会话（服务端要求上传带会话令牌）。会话不落盘、不复用；
``clientLogId`` 本身就是幂等键，重复上传由服务端返回已有记录。
"""
from __future__ import annotations

import threading
import uuid

from PyQt5.QtCore import QThread, pyqtSignal

from .client import ApiError
from .outbox import Outbox


class OutboxUploader(QThread):
    sig_changed = pyqtSignal()
    sig_report = pyqtSignal(str, str)          # (client_log_id, 人话)

    def __init__(self, client, outbox: Outbox, cfg, login_token: str,
                 parent=None):
        super().__init__(parent)
        self.client = client
        self.outbox = outbox
        self.cfg = cfg
        self.login_token = str(login_token or "")
        self._stop = threading.Event()
        self._wake = threading.Event()

    # ── 控制 ────────────────────────────────────────────────────────────────
    def request_stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def wake(self) -> None:
        self._wake.set()

    def counts(self) -> tuple[int, int]:
        return self.outbox.counts()

    def requeue_failed(self) -> int:
        count = self.outbox.requeue_failed()
        if count:
            self.sig_report.emit("", f"已将 {count} 条失败记录重新排队。")
            self.sig_changed.emit()
            self.wake()
        return count

    # ── 线程 ────────────────────────────────────────────────────────────────
    def run(self) -> None:
        try:
            while not self._stop.is_set():
                for entry in self.outbox.pending():
                    if self._stop.is_set():
                        return
                    self._send(entry)
                self._wake.wait(max(1.0, float(self.cfg.retry_s)))
                self._wake.clear()
        finally:
            self.sig_changed.emit()

    def _send(self, entry: dict) -> None:
        cid = str(entry.get("clientLogId") or "")
        if not cid:
            return
        try:
            gz = self.outbox.payload_path(cid).read_bytes()
        except OSError as exc:
            self.outbox.fail(cid, f"压缩日志缺失：{exc}")
            self.sig_report.emit(cid, f"上传永久失败（本地记录保留）：{exc}")
            self.sig_changed.emit()
            return

        metadata = dict(entry.get("metadata") or {})
        test_item = str(metadata.get("testItem")
                        or self.cfg.server_test_item or "")
        sid = str(entry.get("clientSessionId") or "")
        if not sid:
            sid = str(uuid.uuid4())
            self.outbox.set_session(cid, sid)
        try:
            session = self._open_session(sid, test_item, cid)
            metadata["testItem"] = test_item
            metadata["testSessionId"] = session.test_session_id
            receipt = self.client.upload_test_run(
                session.test_session_token, cid, metadata, gz)
        except ApiError as exc:
            if exc.kind == "retryable":
                self._note_retry(entry, exc)
            else:
                self.outbox.fail(cid, str(exc))
                self.sig_report.emit(
                    cid, f"上传永久失败（本地记录保留）：{exc}")
                self.sig_changed.emit()
            return
        except Exception as exc:                 # noqa: BLE001 —— 绝不逃出线程
            self._note_retry(entry, exc)
            return

        self.outbox.remove(cid)
        note = f"已上传 {cid}" + ("（重复）" if receipt.duplicate else "")
        self.sig_report.emit(cid, note)
        self.sig_changed.emit()

    def _open_session(self, client_session_id: str, test_item: str, cid: str):
        """建会话。失效（过期/撤销）就换一个 ID 再试一次。"""
        try:
            return self.client.create_test_session(
                self.login_token, client_session_id,
                self.cfg.host_id, test_item)
        except ApiError as exc:
            if exc.kind == "retryable":
                raise
            sid = str(uuid.uuid4())
            self.outbox.set_session(cid, sid)
            return self.client.create_test_session(
                self.login_token, sid, self.cfg.host_id, test_item)

    def _note_retry(self, entry: dict, exc) -> None:
        cid = str(entry.get("clientLogId") or "")
        text = str(exc)
        if str(entry.get("lastError") or "") == text:
            return                               # 同一个错误不重复刷屏
        self.outbox.set_error(cid, text)
        self.sig_report.emit(cid, f"上传失败，稍后重试：{text}")
        self.sig_changed.emit()
