from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
DEMO_ITEMS = REPO / "items"

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
# `items/_common` 与测试项共享的库（含产线操作实现）按 items 目录导入。
if str(DEMO_ITEMS) not in sys.path:
    sys.path.insert(0, str(DEMO_ITEMS))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="session")
def qt_app():
    from PyQt5.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture
def env() -> dict:
    out = os.environ.copy()
    old = out.get("PYTHONPATH", "")
    out["PYTHONPATH"] = str(SRC) + (os.pathsep + old if old else "")
    out["PYTHONUNBUFFERED"] = "1"
    # 测试不碰真实硬件/SWD/DFU：运行前后置默认关掉，需要的用例自己删掉这个键。
    out["NEXFORM_BENCH_SKIP_LIFECYCLE"] = "1"
    return out


def child_cmd(log_dir: Path, items_dirs, ids, *extra) -> list:
    cmd = [
        sys.executable, "-m", "nexform_bench.runner.child",
        "--run-id", "test-run",
        "--log-dir", str(log_dir),
        "--items", ",".join(ids),
    ]
    for directory in items_dirs:
        cmd += ["--items-dir", str(directory)]
    cmd += list(extra)
    return cmd


def run_child(log_dir: Path, items_dirs, ids, env, *extra, timeout=60,
              cwd=None):
    proc = subprocess.run(child_cmd(log_dir, items_dirs, ids, *extra),
                          capture_output=True, text=True, env=env,
                          timeout=timeout, cwd=str(cwd or REPO))
    events = []
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if line:
            events.append(json.loads(line))
    return proc, events


class EventStream:
    """在后台线程读子进程 stdout 的 JSONL 事件。"""

    def __init__(self, proc: subprocess.Popen):
        self.proc = proc
        self.queue: queue.Queue = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    self.queue.put(json.loads(line))
                except ValueError:
                    continue
        finally:
            self.queue.put(None)

    def wait_for(self, predicate, timeout: float = 20.0) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("等待事件超时")
            event = self.queue.get(timeout=left)
            if event is None:
                raise EOFError("子进程已结束")
            if predicate(event):
                return event

    def drain(self, timeout: float = 10.0) -> list:
        out = []
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return out
            try:
                event = self.queue.get(timeout=left)
            except queue.Empty:
                return out
            if event is None:
                return out
            out.append(event)


def write_item(directory: Path, filename: str, body: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    path.write_text(body, encoding="utf-8")
    return path


def send(proc: subprocess.Popen, message: dict) -> None:
    proc.stdin.write(json.dumps(message) + "\n")
    proc.stdin.flush()


def pump(app, predicate, timeout: float = 45.0, label: str = "条件") -> None:
    """在测试里驱动 Qt 事件循环直到条件成立。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    raise TimeoutError(f"等待{label}超时")
