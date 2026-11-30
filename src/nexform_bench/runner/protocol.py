# -*- coding: utf-8 -*-
"""运行器子进程 ↔ 上位机的事件协议（JSONL）。

子进程把事件同时写到：

- 协议流（原始 stdout，被上位机解析）——**只放协议，不放测试项的 print**；
- `events.jsonl`（落在本次运行目录，事后可查）；
- `items/NN_<测试项>.log`（每个测试项一份可读日志，含时间戳与脚本路径）。

每条事件都带 `ts`（本地 ISO 时间）、`run_id`、`item`（测项 id，可为空）与
`script`（测试项文件绝对路径），保证日志能定位到「哪天、哪次、哪个脚本」。
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import IO, Dict, Optional

_SAFE = re.compile(r"[^0-9A-Za-z_.-]+")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def safe_name(text: str, fallback: str = "item") -> str:
    out = _SAFE.sub("_", str(text or "")).strip("_")
    return out[:80] or fallback


class ProtocolWriter:
    """线程安全的事件出口（测试项线程与急停看门狗线程都会写）。"""

    def __init__(self, stream: IO[str], events_path: Optional[Path] = None,
                 run_id: str = "", item_logs_dir: Optional[Path] = None):
        self._stream = stream
        self._run_id = str(run_id)
        self._lock = threading.Lock()
        self._file = None
        self._item_dir = Path(item_logs_dir) if item_logs_dir else None
        self._item_files: Dict[str, IO[str]] = {}
        if events_path is not None:
            path = Path(events_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            self._file = open(path, "a", encoding="utf-8")
        if self._item_dir is not None:
            self._item_dir.mkdir(parents=True, exist_ok=True)

    def emit(self, event: dict) -> None:
        payload = dict(event)
        payload.setdefault("ts", now_iso())
        if self._run_id:
            payload.setdefault("run_id", self._run_id)
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            try:
                self._stream.write(line + "\n")
                self._stream.flush()
            except (BrokenPipeError, ValueError, OSError):
                pass
            if self._file is not None:
                try:
                    self._file.write(line + "\n")
                    self._file.flush()
                except (ValueError, OSError):
                    pass
            self._write_item_line(payload)

    # ── 每项可读日志 ────────────────────────────────────────────────────────
    def _item_path(self, event: dict) -> Optional[Path]:
        item = str(event.get("item") or "")
        if not item or self._item_dir is None:
            return None
        index = event.get("index")
        prefix = f"{int(index):02d}" if isinstance(index, int) else "00"
        return self._item_dir / f"{prefix}_{safe_name(item)}.log"

    def _write_item_line(self, event: dict) -> None:
        path = self._item_path(event)
        if path is None:
            return
        line = self._format_item_line(event)
        if not line:
            return
        handle = self._item_files.get(str(path))
        if handle is None:
            try:
                handle = open(path, "a", encoding="utf-8")
            except OSError:
                return
            self._item_files[str(path)] = handle
        try:
            handle.write(line + "\n")
            handle.flush()
        except (ValueError, OSError):
            pass

    @staticmethod
    def _format_item_line(event: dict) -> str:
        kind = str(event.get("t") or "")
        ts = str(event.get("ts") or "")
        if kind == "log":
            level = str(event.get("level") or "info").upper()
            return f"[{ts}] {level:<5} {event.get('text') or ''}"
        if kind == "item_start":
            return (f"[{ts}] ===== 开始：{event.get('item')} "
                    f"{event.get('title') or ''} ({event.get('script')}) =====")
        if kind == "item_end":
            detail = str(event.get("detail") or "")
            data = event.get("data") or {}
            extra = ""
            if data:
                extra = " data=" + json.dumps(data, ensure_ascii=False,
                                              separators=(",", ":"))
            return (f"[{ts}] ===== 结束：{event.get('item')} → "
                    f"{event.get('status')} {detail} "
                    f"{event.get('duration_s')}s{extra} =====")
        if kind == "ask":
            return f"[{ts}] 等待人工确认：{event.get('question')}"
        if kind == "progress":
            frac = float(event.get("frac") or 0.0)
            return (f"[{ts}] 进度 {frac * 100:5.1f}% "
                    f"{event.get('text') or ''}")
        return ""

    def close(self) -> None:
        with self._lock:
            if self._file is not None:
                try:
                    self._file.close()
                except OSError:
                    pass
                self._file = None
            for handle in self._item_files.values():
                try:
                    handle.close()
                except OSError:
                    pass
            self._item_files.clear()


def split_protocol_stream():
    """把 fd 1 留给协议，测试项的 print 全部改道 stderr。

    返回协议写入流。调用后 `sys.stdout` 仍指向 fd 1，但 fd 1 已经是 stderr 的
    副本，所以测试项/第三方库的 print 不会污染协议。
    """
    import sys

    protocol = os.fdopen(os.dup(sys.stdout.fileno()), "w",
                         buffering=1, encoding="utf-8", errors="replace")
    sys.stdout.flush()
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    return protocol
