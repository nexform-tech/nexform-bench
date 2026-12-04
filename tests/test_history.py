from __future__ import annotations

from pathlib import Path

from nexform_bench.app.history_dialog import HistoryDialog
from nexform_bench.config import load_config
from nexform_bench.ledger import store


def _row(run_id, date, item, script, result="pass", serial="SN-A"):
    return {
        "date": date,
        "device_serial": serial,
        "run_id": run_id,
        "ts": f"{date}T10:00:00+08:00",
        "tester": "tester",
        "host_id": "bench-01",
        "result": result,
        "item_ids": [item],
        "scripts": [script],
        "run_dir": f"/tmp/{run_id}",
    }


def test_history_filters(tmp_path, qt_app):
    cfg = load_config()
    cfg.logs_dir = tmp_path / "logs"
    store.append_index(cfg, _row("a", "2026-11-28", "arm.home",
                                 "/x/020_home.py"))
    store.append_index(cfg, _row("b", "2026-11-29", "arm.estop",
                                 "/x/030_estop.py", result="fail",
                                 serial="SN-B"))

    dialog = HistoryDialog(cfg)
    assert {r["run_id"] for r in dialog.visible_rows} == {"a", "b"}
    assert dialog.cb_item.findText("arm.home") >= 0

    dialog.ed_date.setText("2026-11-28")
    assert [r["run_id"] for r in dialog.visible_rows] == ["a"]

    dialog.ed_date.clear()
    dialog.ed_script.setText("estop")
    assert [r["run_id"] for r in dialog.visible_rows] == ["b"]

    dialog.ed_script.clear()
    dialog.cb_item.setCurrentText("arm.home")
    assert [r["run_id"] for r in dialog.visible_rows] == ["a"]

    dialog.cb_item.setCurrentText("全部")
    dialog.cb_result.setCurrentText("失败")
    assert [r["run_id"] for r in dialog.visible_rows] == ["b"]

    dialog.cb_result.setCurrentText("全部")
    dialog.ed_serial.setText("sn-a")
    assert [r["run_id"] for r in dialog.visible_rows] == ["a"]


def test_run_dir_falls_back_to_date_run_id(tmp_path):
    cfg = load_config()
    cfg.logs_dir = tmp_path / "logs"
    store.append_index(cfg, {
        "date": "2026-11-29", "run_id": "c", "item_ids": [],
        "scripts": []})
    dialog = HistoryDialog(cfg)
    row = dialog.visible_rows[0]
    assert dialog._run_dir_of(row) == Path(cfg.logs_dir) / "2026-11-29" / "c"
