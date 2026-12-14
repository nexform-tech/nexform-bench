from __future__ import annotations

import json
import subprocess
from pathlib import Path

from conftest import (REPO, EventStream, child_cmd, run_child, send,
                      write_item)

FIXTURE_ITEMS = (Path(__file__).resolve().parents[1]
                 / "tests" / "fixtures" / "items")


def _events(events, kind):
    return [e for e in events if e.get("t") == kind]


def test_demo_run_and_item_log(tmp_path, env):
    log_dir = tmp_path / "run"
    proc, events = run_child(log_dir, [FIXTURE_ITEMS], ["demo.hello"], env)

    assert proc.returncode == 0, proc.stderr
    assert _events(events, "run_start")
    assert _events(events, "run_end")[0]["ok"] is True
    assert [e["item"] for e in _events(events, "item_start")] == ["demo.hello"]
    end = _events(events, "item_end")[0]
    assert end["status"] == "pass"
    assert end["data"] == {"value": 42}

    # 事件文件与协议一一对应
    lines = (log_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == len(events)

    # 每项可读日志：能定位到脚本与时间
    logs = list((log_dir / "items").glob("00_demo.hello.log"))
    assert len(logs) == 1
    text = logs[0].read_text(encoding="utf-8")
    assert "items/demo/010_hello.py" in text
    assert "自检完成" in text
    assert "2026-" in text


def test_order_is_the_given_order(tmp_path, env):
    log_dir = tmp_path / "run"
    proc, events = run_child(
        log_dir, [FIXTURE_ITEMS], ["demo.finalizer", "demo.hello"], env)
    assert proc.returncode == 0
    assert [e["item"] for e in _events(events, "item_start")] == [
        "demo.finalizer", "demo.hello"]


def test_exception_is_isolated(tmp_path, env):
    items = tmp_path / "items"
    write_item(items, "a_fail.py", """
ITEM = {"id": "t.fail", "title": "会抛异常", "order": 1}
def run(ctx):
    raise RuntimeError("boom")
""")
    write_item(items, "b_pass.py", """
ITEM = {"id": "t.pass", "title": "正常", "order": 2}
def run(ctx):
    return ctx.pass_("ok")
""")
    log_dir = tmp_path / "run"
    proc, events = run_child(log_dir, [items], ["t.fail", "t.pass"], env)

    assert proc.returncode == 0
    ends = {e["item"]: e for e in _events(events, "item_end")}
    assert ends["t.fail"]["status"] == "fail"
    assert "boom" in ends["t.fail"]["detail"]
    assert ends["t.pass"]["status"] == "pass"
    assert _events(events, "run_end")[0]["ok"] is False


def test_timeout_aborts_run(tmp_path, env):
    items = tmp_path / "items"
    write_item(items, "slow.py", """
ITEM = {"id": "t.slow", "title": "超时", "order": 1, "timeout_s": 0.3}
def run(ctx):
    ctx.sleep(10)
    return ctx.pass_()
""")
    log_dir = tmp_path / "run"
    proc, events = run_child(log_dir, [items], ["t.slow"], env, timeout=20)

    assert proc.returncode == 3
    assert _events(events, "item_end")[0]["status"] == "fail"
    assert "超时" in _events(events, "item_end")[0]["detail"]
    assert _events(events, "run_end")[0]["aborted"] is True


def test_estop_fires_safety_callback(tmp_path, env):
    items = tmp_path / "items"
    write_item(items, "sleepy.py", """
ITEM = {"id": "t.sleep", "title": "长睡", "order": 1, "timeout_s": 60}
def run(ctx):
    import os
    marker = os.environ["MARKER_PATH"]
    def safety(reason):
        with open(marker, "w", encoding="utf-8") as fh:
            fh.write(reason)
    ctx.on_safety_stop(safety)
    ctx.info("开始长睡")
    ctx.sleep(30)
    return ctx.pass_()
""")
    marker = tmp_path / "safety.txt"
    env = dict(env)
    env["MARKER_PATH"] = str(marker)
    log_dir = tmp_path / "run"
    proc = subprocess.Popen(
        child_cmd(log_dir, [items], ["t.sleep"]),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, env=env, cwd=str(REPO))
    stream = EventStream(proc)
    try:
        stream.wait_for(lambda e: e.get("t") == "item_start", timeout=20)
        send(proc, {"t": "estop"})
        end = stream.wait_for(lambda e: e.get("t") == "run_end", timeout=20)
        assert end["aborted"] is True
    finally:
        proc.wait(timeout=20)
    assert marker.read_text(encoding="utf-8") == "急停"
    assert proc.returncode == 3


def test_ask_answer_roundtrip(tmp_path, env):
    items = tmp_path / "items"
    write_item(items, "ask.py", """
ITEM = {"id": "t.ask", "title": "问一句", "order": 1}
def run(ctx):
    ok = ctx.confirm("通过吗？", default=True)
    return ctx.pass_("ok") if ok else ctx.fail("操作员判不通过")
""")
    log_dir = tmp_path / "run"
    proc = subprocess.Popen(
        child_cmd(log_dir, [items], ["t.ask"]),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, env=env, cwd=str(REPO))
    stream = EventStream(proc)
    try:
        ask = stream.wait_for(lambda e: e.get("t") == "ask", timeout=20)
        send(proc, {"t": "answer", "ask_id": ask["ask_id"], "value": False})
        end = stream.wait_for(lambda e: e.get("t") == "item_end", timeout=20)
        assert end["status"] == "fail"
        assert "不通过" in end["detail"]
    finally:
        proc.wait(timeout=20)
    assert proc.returncode == 0


def test_ask_number_roundtrip(tmp_path, env):
    items = tmp_path / "items"
    write_item(items, "asknum.py", """
ITEM = {"id": "t.asknum", "title": "问个数", "order": 1}
def run(ctx):
    value = ctx.ask_number("千分表读数", default=0.0,
                           minimum=-1.0, maximum=1.0, decimals=3)
    return ctx.pass_(f"读数 {value:.3f}")
""")
    log_dir = tmp_path / "run"
    proc = subprocess.Popen(
        child_cmd(log_dir, [items], ["t.asknum"]),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, env=env, cwd=str(REPO))
    stream = EventStream(proc)
    try:
        ask = stream.wait_for(lambda e: e.get("t") == "ask", timeout=20)
        assert ask["kind"] == "number"
        assert ask["minimum"] == -1.0 and ask["maximum"] == 1.0
        send(proc, {"t": "answer", "ask_id": ask["ask_id"], "value": 0.125})
        end = stream.wait_for(lambda e: e.get("t") == "item_end", timeout=20)
        assert end["status"] == "pass"
        assert "0.125" in end["detail"]
    finally:
        proc.wait(timeout=20)
    assert proc.returncode == 0


def test_ask_number_cancel_returns_none(tmp_path, env):
    items = tmp_path / "items"
    write_item(items, "asknum_cancel.py", """
ITEM = {"id": "t.asknum_cancel", "title": "取消读数", "order": 1}
def run(ctx):
    value = ctx.ask_number("千分表读数", default=0.0)
    return ctx.pass_("取消") if value is None else ctx.fail("不该有读数")
""")
    log_dir = tmp_path / "run"
    proc = subprocess.Popen(
        child_cmd(log_dir, [items], ["t.asknum_cancel"]),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, env=env, cwd=str(REPO))
    stream = EventStream(proc)
    try:
        ask = stream.wait_for(lambda e: e.get("t") == "ask", timeout=20)
        send(proc, {"t": "answer", "ask_id": ask["ask_id"], "value": None})
        end = stream.wait_for(lambda e: e.get("t") == "item_end", timeout=20)
        assert end["status"] == "pass"
        assert end["detail"] == "取消"
    finally:
        proc.wait(timeout=20)
    assert proc.returncode == 0


def test_manifest_error_is_reported_but_run_continues(tmp_path, env):
    items = tmp_path / "items"
    write_item(items, "good.py", """
ITEM = {"id": "t.good", "title": "正常", "order": 1}
def run(ctx):
    return ctx.pass_()
""")
    (items / "bad.py").write_text("raise RuntimeError('import boom')\n",
                                  encoding="utf-8")
    log_dir = tmp_path / "run"
    proc, events = run_child(log_dir, [items], ["t.good"], env)

    assert proc.returncode == 0
    errors = [e for e in _events(events, "log") if e.get("level") == "error"]
    assert any("import boom" in e.get("text", "") for e in errors)
    assert _events(events, "run_end")[0]["ok"] is True


def test_missing_item_is_skipped_with_error(tmp_path, env):
    log_dir = tmp_path / "run"
    proc, events = run_child(log_dir, [FIXTURE_ITEMS], ["demo.not_there", "demo.hello"], env)
    assert proc.returncode == 0
    assert any("找不到测试项" in e.get("text", "")
               for e in _events(events, "log"))
    assert _events(events, "run_end")[0]["ok"] is False


def test_per_item_log_is_complete(tmp_path, env):
    log_dir = tmp_path / "run"
    proc, _events = run_child(log_dir, [FIXTURE_ITEMS], ["demo.hello"], env, "--fake")
    assert proc.returncode == 0
    text = (log_dir / "items" / "00_demo.hello.log").read_text(encoding="utf-8")
    assert "开始：demo.hello" in text
    assert "进度" in text
    assert "data=" in text

    meta = json.loads((log_dir / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["schema"] == "nexform.bench.run_meta.v1"
    assert [item["id"] for item in meta["items"]] == ["demo.hello"]
    assert "hardware_config" in meta


def test_run_meta_records_the_effective_hardware_config(tmp_path, env):
    """界面参数合并出的运行配置（环境变量）要记进 run_meta。"""
    hw = tmp_path / "hardware.yaml"
    hw.write_text("arm:\n  speed: 0.41\n", encoding="utf-8")
    env["NEXFORM_BENCH_HW_CONFIG"] = str(hw)

    log_dir = tmp_path / "run"
    proc, _events = run_child(log_dir, [FIXTURE_ITEMS], ["demo.hello"],
                              env, "--fake")
    assert proc.returncode == 0, proc.stderr

    meta = json.loads((log_dir / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["hardware_config"]["arm"]["speed"] == 0.41
