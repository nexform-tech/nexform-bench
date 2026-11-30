# -*- coding: utf-8 -*-
"""用假 SDK 跑真实测试项的**完整逻辑**（不 --fake 短路）。

覆盖：会话打开/关闭、状态采样、判据、人工确认（自动回答）、安全回调、
动作结果解析。SDK 来源是 tests/fakesdk，通过环境变量钉住。
"""
from __future__ import annotations

from item_fixtures import REAL_ITEMS, ends_by_id, run_with_fake_sdk


def test_real_items_full_logic_with_fake_sdk(tmp_path, env):
    proc, events, log_dir = run_with_fake_sdk(tmp_path, env, REAL_ITEMS)
    assert proc.returncode == 0, proc.stderr

    ends = ends_by_id(events)
    assert set(ends) == set(REAL_ITEMS)
    failures = {item: ends[item] for item in REAL_ITEMS
                if ends[item]["status"] != "pass"}
    assert not failures, failures
    assert [e for e in events if e.get("t") == "run_end"][0]["ok"] is True

    # 单项日志里应该能看到 SDK 实际来源（假 SDK）
    text = (log_dir / "items" / "00_arm.pretest.log").read_text(encoding="utf-8")
    assert "fakesdk" in text
