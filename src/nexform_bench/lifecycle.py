# -*- coding: utf-8 -*-
"""运行生命周期：开始前激活，结束后擦除授权。

参考旧产线上位机的两个脚本，已复制到 `tools/activation/`（ASCII 文件名）：

- `activate.py`（0x3F）：读 0x2F → 领凭据（云端或本地 lic.json）→ 写入 → 回读；
- `erase_license.py`：0x15 进 DFU → 擦 sector 6 → reset → 重连回读 `state == 0`。

本模块只做三件事：按 `config/hardware.yaml` 的 `lifecycle` 段组装参数、
把脚本输出转发到运行日志、把结果交给执行器并入 `run_end`。

⚠ 擦除会让臂失能（DFU 需要），有重力负载会下垂；脚本在 `--disable` 下执行。
⚠ 云端激活会提交 `production.yaml` 的联系人信息；要离线请配 `license_file`。
"""
from __future__ import annotations

import os
import shlex
import subprocess
import threading
from pathlib import Path
from typing import Callable, Optional, Tuple

import yaml

Emit = Callable[[dict], None]
Hook = Callable[[Emit], dict]

ENV_HW_CONFIG = "NEXFORM_BENCH_HW_CONFIG"
#: 跳过运行前后置（自动化测试 / 排障时用）。
ENV_SKIP = "NEXFORM_BENCH_SKIP_LIFECYCLE"


def _data_root() -> Path:
    try:
        from .paths import data_root
        return data_root()
    except Exception:                            # noqa: BLE001
        return Path(__file__).resolve().parents[2]


def config_path() -> Path:
    override = os.environ.get(ENV_HW_CONFIG, "").strip()
    if override:
        return Path(override).expanduser()
    return _data_root() / "config" / "hardware.yaml"


def load_config() -> dict:
    path = config_path()
    if not path.is_file():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def resolve_path(value) -> Path:
    path = Path(str(value or "")).expanduser()
    if path and not path.is_absolute():
        path = _data_root() / path
    return path


def _script_cmd(section: dict, script: Path, extra: list) -> list:
    python = str(section.get("python") or "").strip()
    if python:
        return [str(Path(python).expanduser()), str(script), *extra]
    return [str(script), *extra]


def _run_script(emit: Emit, label: str, cmd: list, timeout_s: float,
                cwd: Path) -> int:
    emit({"t": "log", "level": "info",
          "text": f"[{label}] " + " ".join(shlex.quote(str(c)) for c in cmd)})
    env = os.environ.copy()
    env.setdefault("PYTHONUNBUFFERED", "1")
    try:
        proc = subprocess.Popen(
            cmd, cwd=str(cwd), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1)
    except OSError as exc:
        emit({"t": "log", "level": "error",
              "text": f"[{label}] 无法启动：{exc}"})
        return -1

    def _pump() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            text = line.rstrip()
            if text:
                emit({"t": "log", "level": "info",
                      "text": f"[{label}] {text}"})

    reader = threading.Thread(target=_pump, daemon=True)
    reader.start()
    try:
        code = proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        emit({"t": "log", "level": "error",
              "text": f"[{label}] 超时（>{timeout_s:g}s），已终止"})
        code = -1
    finally:
        reader.join(timeout=2.0)
    return int(code)


def _hook_result(code: int, label: str, script: Path) -> dict:
    if code == 0:
        return {"ok": True, "detail": f"{label}完成", "returncode": 0,
                "script": str(script)}
    return {"ok": False, "returncode": code, "script": str(script),
            "detail": f"{label}脚本退出码 {code}"}


def _activation_hook(section: dict) -> Optional[Hook]:
    if not bool(section.get("enabled", False)):
        return None
    timeout_s = float(section.get("timeout_s") or 180.0)

    def hook(emit: Emit) -> dict:
        script = resolve_path(section.get("script"))
        if not script.is_file():
            return {"ok": False,
                    "detail": f"激活脚本不存在：{script or '(未配置)'}"}
        args = ["--yes"]
        host = resolve_path(section.get("host"))
        if str(section.get("host") or "").strip():
            args += ["--host", str(host)]
        license_file = str(section.get("license_file") or "").strip()
        if license_file:
            args += ["--license", str(resolve_path(license_file))]
        config = str(section.get("config") or "").strip()
        if config:
            args += ["--config", str(resolve_path(config))]
        if bool(section.get("disable_if_enabled", False)):
            args.append("--disable")
        emit({"t": "log", "level": "info",
              "text": "前置：激活 STM32 授权（在此之前不能使能）"})
        code = _run_script(emit, "激活",
                           _script_cmd(section, script, args),
                           timeout_s, script.parent)
        return _hook_result(code, "激活", script)

    return hook


def _erase_hook(section: dict) -> Optional[Hook]:
    if not bool(section.get("enabled", False)):
        return None
    timeout_s = float(section.get("timeout_s") or 240.0)

    def hook(emit: Emit) -> dict:
        script = resolve_path(section.get("script"))
        if not script.is_file():
            return {"ok": False,
                    "detail": f"擦除脚本不存在：{script or '(未配置)'}"}
        args = ["--yes"]
        host = resolve_path(section.get("host"))
        if str(section.get("host") or "").strip():
            args += ["--host", str(host)]
        dfu_timeout = str(section.get("dfu_timeout_s") or "").strip()
        if dfu_timeout:
            args += ["--timeout", dfu_timeout]
        if bool(section.get("disable_if_enabled", True)):
            args.append("--disable")
        emit({"t": "log", "level": "warn",
              "text": "收尾：擦除 STM32 授权（会先失能，臂可能下垂）"})
        code = _run_script(emit, "擦除",
                           _script_cmd(section, script, args),
                           timeout_s, script.parent)
        return _hook_result(code, "擦除", script)

    return hook


def build_hooks(*, fake: bool = False, dry_run: bool = False,
                config: Optional[dict] = None
                ) -> Tuple[Optional[Hook], Optional[Hook]]:
    """按配置生成 (pre, post)；未启用/假运行返回 (None, None)。"""
    if fake or dry_run:
        return None, None
    if os.environ.get(ENV_SKIP, "").strip().lower() in ("1", "true", "yes", "on"):
        return None, None
    data = config if config is not None else load_config()
    lifecycle = data.get("lifecycle") if isinstance(data, dict) else None
    if not isinstance(lifecycle, dict):
        return None, None
    activation = lifecycle.get("activation")
    erase = lifecycle.get("erase")
    pre = _activation_hook(activation) if isinstance(activation, dict) else None
    post = _erase_hook(erase) if isinstance(erase, dict) else None
    return pre, post
