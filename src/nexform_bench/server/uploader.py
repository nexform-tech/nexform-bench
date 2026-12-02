# -*- coding: utf-8 -*-
"""后台上传线程：按退避节奏发送 outbox，启动时续传。"""
from __future__ import annotations

import random
import threading
import time

from PyQt5.QtCore import QThread, pyqtSignal

from .client import ApiError
from .outbox import STATUS_PENDING, STATUS_PERMANENT, Outbox


class OutboxUploader(QThread):
    sig_changed = pyqtSignal()
    sig_report = pyqtSignal(str, str)          # (client_log_id, 人话)

    def __init__(self, client, outbox: Outbox, cfg, parent=None):
        super().__init__(parent)
        self.client = client
        self.outbox = outbox
        self.cfg = cfg
        self._stop = threading.Event()
        self._wake = threading.Event()

    # ── 控制 ────────────────────────────────────────────────────────────────
    def request_stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def wake(self) -> None:
        self._wake.set()

    def counts(self, tester: str = "") -> tuple[int, int]:
        return self.outbox.counts(tester)

    def requeue_permanent(self, tester: str = "") -> int:
        count = self.outbox.requeue_permanent(tester)
        if count:
            self.sig_report.emit("", f"已将 {count} 条永久失败记录重新排队。")
            self.sig_changed.emit()
            self.wake()
        return count

    # ── 线程 ────────────────────────────────────────────────────────────────
    def run(self) -> None:
        try:
            while not self._stop.is_set():
                entry = self.outbox.next_due()
                if entry is None:
                    self._wake.wait(2.0)
                    self._wake.clear()
                    continue
                self._process(entry)
        finally:
            self.sig_changed.emit()

    def _process(self, entry: dict) -> None:
        cid = str(entry.get("clientLogId") or "")
        if not cid:
            return
        token = str(entry.get("testSessionToken") or "")

        # 重启/超时后先对账：服务端已有则清理，明确没有才补传。
        if int(entry.get("attempts") or 0) > 0:
            try:
                self.client.get_test_run(token, cid)
                self.outbox.remove(cid)
                self.sig_report.emit(cid, "服务器已有该日志，已清理待上传条目。")
                self.sig_changed.emit()
                return
            except ApiError as exc:
                if exc.code == 404:
                    pass
                elif exc.kind == "retryable":
                    self._retry(entry, exc)
                    return
                else:
                    self._permanent(entry, exc)
                    return
            except Exception as exc:             # noqa: BLE001
                self._retry(entry, exc)
                return

        payload = self.outbox.payload_path(cid)
        try:
            gz = payload.read_bytes()
        except OSError as exc:
            self._permanent(entry, f"压缩日志缺失或不可读：{exc}")
            return

        metadata = entry.get("metadata") or {}
        try:
            receipt = self.client.upload_test_run(token, cid, metadata, gz)
        except ApiError as exc:
            if exc.kind == "retryable":
                self._retry(entry, exc)
            else:
                self._permanent(entry, exc)
            return
        except Exception as exc:                 # noqa: BLE001 —— 绝不逃出线程
            self._retry(entry, exc)
            return

        self.outbox.remove(cid)
        note = f"已上传 {cid}" + ("（重复）" if receipt.duplicate else "")
        self.sig_report.emit(cid, note)
        self.sig_changed.emit()

    # ── 结果 ────────────────────────────────────────────────────────────────
    def _retry(self, entry: dict, exc) -> None:
        attempts = int(entry.get("attempts") or 0) + 1
        base = max(1.0, float(self.cfg.retry_base_s))
        cap = max(base, float(self.cfg.retry_max_s))
        delay = min(cap, base * (2 ** (attempts - 1)))
        delay *= 1.0 + random.uniform(0.0, max(0.0, float(self.cfg.retry_jitter)))
        retry_after = float(getattr(exc, "retry_after", 0.0) or 0.0)
        if retry_after > delay:
            delay = retry_after
        cid = str(entry.get("clientLogId"))
        self.outbox.mark(cid, attempts=attempts,
                         nextAt=time.time() + delay,
                         lastError=str(exc), status=STATUS_PENDING)
        self.sig_report.emit(cid, f"上传失败，{int(delay)} 秒后重试：{exc}")
        self.sig_changed.emit()

    def _permanent(self, entry: dict, exc) -> None:
        cid = str(entry.get("clientLogId"))
        self.outbox.mark(cid, status=STATUS_PERMANENT, lastError=str(exc),
                         attempts=int(entry.get("attempts") or 0) + 1)
        self.sig_report.emit(cid, f"上传永久失败（本地记录保留）：{exc}")
        self.sig_changed.emit()
