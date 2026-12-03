# -*- coding: utf-8 -*-
"""产线工具的步骤记录与 --yes 语义。"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from nexform_bench.production.report import Context  # noqa: E402


def test_yes_skips_confirmations_and_continues():
    ctx = Context(yes=True)
    assert ctx.confirm("确认烧录？", default=False) is True


def test_summary_counts_steps(capsys):
    ctx = Context(yes=True)
    ctx.step("连接", True, "ok")
    ctx.step("烧录", False, "failed")
    summary = ctx.summary()
    assert summary["passed"] == 1
    assert summary["failed"] == 1
    assert [step["name"] for step in summary["steps"]] == ["连接", "烧录"]
