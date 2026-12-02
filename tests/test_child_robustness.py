from __future__ import annotations

import json
from pathlib import Path

from conftest import run_child, write_item


def _item(body: str) -> str:
    return body


def test_item_stdout_does_not_pollute_protocol(tmp_path, env):
    items = tmp_path / "items"
    write_item(items, "noisy.py", _item("""
ITEM = {"id": "t.noisy", "title": "会打印", "order": 1}
def run(ctx):
    print('{"t":"fake_event","item":"t.noisy"}')
    print("SHOULD_NOT_BE_PROTOCOL")
    return ctx.pass_("ok")
"""))
    log_dir = tmp_path / "run"
    proc, events = run_child(log_dir, [items], ["t.noisy"], env)

    assert proc.returncode == 0
    assert not [e for e in events if e.get("t") == "fake_event"]
    assert [e for e in events if e.get("t") == "run_end"][0]["ok"] is True
    assert "SHOULD_NOT_BE_PROTOCOL" in (proc.stderr or "")


def test_bad_return_type_is_a_failure(tmp_path, env):
    items = tmp_path / "items"
    write_item(items, "badret.py", _item("""
ITEM = {"id": "t.badret", "title": "返回 42", "order": 1}
def run(ctx):
    return 42
"""))
    log_dir = tmp_path / "run"
    proc, events = run_child(log_dir, [items], ["t.badret"], env)

    assert proc.returncode == 0
    end = [e for e in events if e.get("t") == "item_end"][0]
    assert end["status"] == "fail"
    assert "返回类型" in end["detail"]


def test_unicode_log_roundtrip(tmp_path, env):
    items = tmp_path / "items"
    write_item(items, "cn.py", _item("""
ITEM = {"id": "t.cn", "title": "中文", "order": 1}
def run(ctx):
    ctx.info("中文日志 ✓ 123")
    return ctx.pass_("完成")
"""))
    log_dir = tmp_path / "run"
    proc, events = run_child(log_dir, [items], ["t.cn"], env)

    logs = [e for e in events if e.get("t") == "log"]
    assert any("中文日志 ✓ 123" in e.get("text", "") for e in logs)
    text = (log_dir / "items" / "00_t.cn.log").read_text(encoding="utf-8")
    assert "中文日志 ✓ 123" in text


def test_jsonl_is_valid_on_every_line(tmp_path, env):
    items = tmp_path / "items"
    write_item(items, "ok.py", _item("""
ITEM = {"id": "t.ok", "title": "正常", "order": 1}
def run(ctx):
    for i in range(50):
        ctx.log(f"第 {i} 行")
    return ctx.pass_()
"""))
    log_dir = tmp_path / "run"
    proc, _events = run_child(log_dir, [items], ["t.ok"], env)

    lines = (log_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) >= 50
    for line in lines:
        assert isinstance(json.loads(line), dict)


def test_item_script_absolute_path_in_events(tmp_path, env):
    items = tmp_path / "items"
    write_item(items, "p.py", _item("""
ITEM = {"id": "t.p", "title": "路径", "order": 1}
def run(ctx):
    return ctx.pass_()
"""))
    log_dir = tmp_path / "run"
    proc, events = run_child(log_dir, [items], ["t.p"], env)
    starts = [e for e in events
              if e.get("t") in ("item_start", "item_end")]
    assert starts
    assert all(Path(e["script"]).is_absolute() for e in starts)
