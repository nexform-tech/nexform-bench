# -*- coding: utf-8 -*-
"""运行器子进程的 Qt 封装（QProcess）。

stdout = 事件协议，stderr = 测试项原始输出。两个通道分开读，避免测试项的
print 把协议撑坏。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Iterable, Optional

from PyQt5.QtCore import QObject, QProcess, QProcessEnvironment, pyqtSignal

import nexform_bench

from ..paths import is_frozen


def package_src_dir() -> str:
    if is_frozen():
        return ""
    return str(Path(nexform_bench.__file__).resolve().parents[1])


def child_env() -> dict:
    env = os.environ.copy()
    src = package_src_dir()
    if src:
        old = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = src + (os.pathsep + old if old else "")
    env.setdefault("PYTHONUNBUFFERED", "1")
    return env


def _module_args(flag: str, module: str) -> list:
    """冻结包没有 `python -m`：用同一个 exe 的内部标志。"""
    if is_frozen():
        return [sys.executable, flag]
    return [sys.executable, "-m", module]


def list_items(items_dirs: Iterable[Path], timeout_s: float = 30.0) -> dict:
    """在独立进程里发现测试项，上位机进程不导入测试项代码。"""
    args = _module_args("--run-listing", "nexform_bench.runner.listing")
    args.append("--json")
    for directory in items_dirs:
        args += ["--items-dir", str(directory)]
    proc = subprocess.run(args, capture_output=True, text=True,
                          env=child_env(), timeout=timeout_s)
    if proc.returncode not in (0, 1):
        raise RuntimeError(
            f"测试项发现失败（退出码 {proc.returncode}）："
            f"{proc.stderr.strip() or proc.stdout.strip()}")
    text = (proc.stdout or "").strip().splitlines()
    line = text[-1] if text else "{}"
    try:
        return json.loads(line)
    except ValueError as exc:
        raise RuntimeError(f"测试项发现输出不是 JSON：{line[:200]}") from exc


class RunClient(QObject):
    sig_event = pyqtSignal(dict)
    sig_stderr = pyqtSignal(str)
    sig_finished = pyqtSignal(int, int)
    sig_error = pyqtSignal(str)

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.proc: Optional[QProcess] = None
        self._stdout_buf = ""

    # ── 启动 ────────────────────────────────────────────────────────────────
    def start(self, *, run_id: str, item_ids: list, log_dir: Path,
              fake: bool = False, dry_run: bool = False,
              hardware_config: Optional[Path] = None,
              criteria_file: Optional[Path] = None) -> None:
        args = _module_args("--run-child", "nexform_bench.runner.child")[1:]
        args += [
            "--run-id", str(run_id),
            "--log-dir", str(log_dir),
            "--items", ",".join(str(x) for x in item_ids),
            "--default-timeout", str(float(self.cfg.default_item_timeout_s)),
        ]
        for directory in self.cfg.items_dirs:
            args += ["--items-dir", str(directory)]
        if criteria_file is not None:
            # 本次运行专用判据（界面停稳时间已合并）。
            criteria = Path(criteria_file)
        else:
            override = os.environ.get("NEXFORM_BENCH_CRITERIA_FILE", "")
            criteria = (Path(override) if override
                        else Path(self.cfg.root) / "config" / "criteria.yaml")
        if criteria.is_file():
            args += ["--criteria-file", str(criteria)]
        if fake:
            args.append("--fake")
        if dry_run:
            args.append("--dry-run")

        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.SeparateChannels)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONPATH", child_env().get("PYTHONPATH", ""))
        env.insert("PYTHONUNBUFFERED", "1")
        if hardware_config is not None:
            # 本次运行专用的硬件配置（界面速度/负载已合并）。
            env.insert("NEXFORM_BENCH_HW_CONFIG", str(hardware_config))
        proc.setProcessEnvironment(env)
        proc.readyReadStandardOutput.connect(self._on_stdout)
        proc.readyReadStandardError.connect(self._on_stderr)
        proc.finished.connect(self._on_finished)
        proc.errorOccurred.connect(self._on_error)
        self.proc = proc
        self._stdout_buf = ""
        proc.start(sys.executable, args)
        proc.waitForStarted(5000)

    # ── 控制 ────────────────────────────────────────────────────────────────
    def running(self) -> bool:
        return (self.proc is not None
                and self.proc.state() != QProcess.NotRunning)

    def send(self, message: dict) -> bool:
        if not self.running():
            return False
        data = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        return self.proc.write(data) >= 0

    def stop(self) -> None:
        self.send({"t": "stop"})

    def estop(self) -> None:
        self.send({"t": "estop"})

    def terminate(self) -> None:
        if self.running():
            self.proc.terminate()

    def kill(self) -> None:
        if self.running():
            self.proc.kill()

    def wait(self, ms: int) -> bool:
        if self.proc is None:
            return True
        return self.proc.waitForFinished(ms)

    # ── 读取 ────────────────────────────────────────────────────────────────
    def _on_stdout(self) -> None:
        if self.proc is None:
            return
        chunk = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
        self._stdout_buf += chunk
        while "\n" in self._stdout_buf:
            line, self._stdout_buf = self._stdout_buf.split("\n", 1)
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                self.sig_stderr.emit(line + "\n")
                continue
            if isinstance(event, dict):
                self.sig_event.emit(event)

    def _on_stderr(self) -> None:
        if self.proc is None:
            return
        text = bytes(self.proc.readAllStandardError()).decode("utf-8", "replace")
        if text:
            self.sig_stderr.emit(text)

    def _on_finished(self, code: int, status) -> None:
        # 收尾时把残留的半行协议也交出去。
        if self._stdout_buf.strip():
            try:
                self.sig_event.emit(json.loads(self._stdout_buf.strip()))
            except ValueError:
                self.sig_stderr.emit(self._stdout_buf)
        self._stdout_buf = ""
        self.sig_finished.emit(int(code), int(status))

    def _on_error(self, error) -> None:
        self.sig_error.emit(f"运行器进程错误：{error}")
