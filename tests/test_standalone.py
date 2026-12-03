# -*- coding: utf-8 -*-
"""每个测试项文件都必须能单独跑：python items/<domain>/<item>.py --fake"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
ITEMS = REPO / "items"

ITEM_FILES = sorted(
    path for path in ITEMS.rglob("*.py")
    if "_common" not in path.parts and not path.name.startswith("_")
)


@pytest.mark.parametrize("path", ITEM_FILES, ids=lambda p: p.stem)
def test_item_runs_standalone_in_fake_mode(path, env):
    proc = subprocess.run(
        [sys.executable, str(path), "--fake", "--yes"],
        capture_output=True, text=True, env=env, cwd=str(REPO), timeout=60)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert "结果：PASS" in proc.stdout
    assert "运行目录" in proc.stdout


def test_standalone_writes_complete_log(tmp_path, env):
    run_dir = tmp_path / "run"
    proc = subprocess.run(
        [sys.executable, "items/arm/050_zero_g.py", "--fake", "--yes",
         "--run-dir", str(run_dir)],
        capture_output=True, text=True, env=env, cwd=str(REPO), timeout=60)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    for name in ("console.log", "events.jsonl", "result.json"):
        assert (run_dir / name).is_file(), name

    log = (run_dir / "console.log").read_text(encoding="utf-8")
    assert "说明：" in log
    assert "判据：" in log
    assert "hold_s" in log

    record = __import__("json").loads(
        (run_dir / "result.json").read_text(encoding="utf-8"))
    assert record["schema"] == "nexform.bench.standalone.v1"
    assert record["result"] == "pass"
    assert record["criteria"]["hold_s"] == 3.0
    assert record["description"]


def test_standalone_info_prints_description(env):
    proc = subprocess.run(
        [sys.executable, "items/arm/050_zero_g.py", "--info"],
        capture_output=True, text=True, env=env, cwd=str(REPO), timeout=30)
    assert proc.returncode == 0
    assert "arm.zero_g" in proc.stdout
    assert "说明" in proc.stdout
    assert "hold_s" in proc.stdout
    assert "文档" in proc.stdout


def test_standalone_number_reading_requires_tty(monkeypatch):
    """`--yes` 不能替人填千分表读数；非交互终端必须判取消（返回 None）。"""
    from types import SimpleNamespace

    monkeypatch.syspath_prepend(str(ITEMS))
    from _common.standalone import _Executor

    executor = _Executor(yes=True)
    spec = SimpleNamespace(id="t.number", path="items/t.py")
    value = executor.ask(spec, "千分表读数", default=0.0,
                         number={"unit": "mm", "minimum": -10.0,
                                 "maximum": 10.0})
    assert value is None
