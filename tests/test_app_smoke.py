from __future__ import annotations

from types import SimpleNamespace

import pytest


from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtWidgets import QMessageBox  # noqa: E402

from nexform_bench.app.main_window import MainWindow  # noqa: E402
from nexform_bench.config import load_config  # noqa: E402


def _session():
    return SimpleNamespace(username="tester", display_name="产线演示账号",
                           token="t", is_admin=False)


def _table(window, item_id):
    return window.item_tables[window._group_of(item_id)]


def test_main_window_lists_demo_items(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    window = MainWindow(cfg, _session(), None)
    ids = [window.specs[i]["id"] for i in window.order]
    assert "arm.pretest" in ids
    assert "arm.finalizer" in ids
    # 每个目录一个 tab 页；所有页的行数加起来等于测试项数。
    assert sum(table.rowCount() for table in window.item_tables.values()) == len(
        window.order)
    assert window._row_of("arm.pretest") >= 0
    # 前后置固定行：第一行激活、最后一行擦除，不在可勾选集合里。
    assert window.order[0] == "arm.lifecycle_activate"
    assert window.order[-1] == "arm.lifecycle_erase"
    assert window.specs["arm.lifecycle_activate"]["fixed"] is True
    assert window.specs["arm.lifecycle_erase"]["fixed"] is True
    assert "arm.lifecycle_activate" not in window.checked
    assert "arm.lifecycle_erase" not in window.checked
    # 所有 Tab 页里，默认可用的项都勾选（固定行除外）。
    enabled = {i for i in window.order
               if not window._is_disabled(i)
               and not window.specs[i].get("fixed")}
    assert window.checked == enabled


def test_run_settings_widgets(qt_app, tmp_path):
    """界面速度/末端负载：默认取配置，勾选控制质量/质心可用，收集值正确。"""
    cfg = load_config()
    cfg.items_allow = []
    cfg.write_root = tmp_path
    window = MainWindow(cfg, _session(), None)

    assert window.speed_spin.value() == pytest.approx(0.2)
    assert window.trajectory_speed_spin.value() == pytest.approx(1.0)
    assert window.hold_spin.value() == pytest.approx(10.0)
    assert window.payload_check.isChecked() is False
    assert not window.mass_spin.isEnabled()

    window.payload_check.setChecked(True)
    assert window.mass_spin.isEnabled()
    assert window.com_spins[0].isEnabled()

    window.speed_spin.setValue(0.50)
    window.trajectory_speed_spin.setValue(0.60)
    window.hold_spin.setValue(12.5)
    window.mass_spin.setValue(1.200)
    window.com_spins[2].setValue(0.050)
    assert window._collect_run_settings() == {
        "speed": pytest.approx(0.50),
        "trajectory_speed": pytest.approx(0.60),
        "repeat_hold_s": pytest.approx(12.5),
        "payload_enabled": True,
        "mass": pytest.approx(1.200),
        "com": [pytest.approx(0.0), pytest.approx(0.0), pytest.approx(0.050)],
        "dxl_bluetooth": "49:F9:E5:CA:DB:88",
    }


def test_start_run_writes_runtime_hardware_config(qt_app, tmp_path,
                                                  monkeypatch):
    """开始测试时：界面值写进运行目录的 hardware.yaml 并交给子进程。"""
    import nexform_bench.app.main_window as mw
    import yaml

    cfg = load_config()
    cfg.items_allow = []
    cfg.write_root = tmp_path
    cfg.logs_dir = tmp_path / "logs"
    window = MainWindow(cfg, _session(), None)
    window.run_serial = "SN-TEST"
    window.ask_start_confirmation = False
    window.speed_spin.setValue(0.55)
    window.trajectory_speed_spin.setValue(0.70)
    window.hold_spin.setValue(12.0)
    window.payload_check.setChecked(True)
    window.mass_spin.setValue(1.500)
    window.com_spins[0].setValue(0.020)

    captured = {}

    class StubRunner:
        def __init__(self, cfg, parent=None):
            self.sig_event = SimpleNamespace(connect=lambda *_a: None)
            self.sig_stderr = SimpleNamespace(connect=lambda *_a: None)
            self.sig_finished = SimpleNamespace(connect=lambda *_a: None)
            self.sig_error = SimpleNamespace(connect=lambda *_a: None)

        def start(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(mw, "RunClient", StubRunner)
    window._start_run(["arm.pretest"])

    hw_path = captured["hardware_config"]
    assert hw_path == window.run_dir / "hardware.yaml"
    merged = yaml.safe_load(hw_path.read_text(encoding="utf-8"))
    assert merged["arm"]["speed"] == pytest.approx(0.55)
    assert merged["arm"]["trajectory_speed"] == pytest.approx(0.70)
    assert merged["end_effector"]["mass_kg"] == pytest.approx(1.5)
    assert merged["end_effector"]["com_m"][0] == pytest.approx(0.02)

    criteria_path = captured["criteria_file"]
    assert criteria_path == window.run_dir / "criteria.yaml"
    criteria = yaml.safe_load(criteria_path.read_text(encoding="utf-8"))
    assert criteria["arm.repeat"]["hold_s"] == pytest.approx(12.0)
    window.console.close()


def test_order_can_be_changed(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    window = MainWindow(cfg, _session(), None)
    target = "arm.pretest"
    table = _table(window, target)
    before = window.order.index(target)
    window.item_tabs.setCurrentWidget(table)
    table.selectRow(window._row_of(target))
    window._move_selected(1)
    assert window.order.index(target) == before + 1
    moved_table = _table(window, target)
    assert moved_table.item(window._row_of(target), 1).data(
        Qt.UserRole) == target


def test_checkbox_selection_drives_start_list(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    window = MainWindow(cfg, _session(), None)
    row = window._row_of("arm.pretest")
    item = _table(window, "arm.pretest").item(row, 0)
    item.setCheckState(Qt.Unchecked)
    assert "arm.pretest" not in window.checked
    item.setCheckState(Qt.Checked)
    assert "arm.pretest" in window.checked


def test_disabled_items_are_unchecked_but_can_be_manually_enabled(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    cfg.disabled_items = ["arm.aging"]
    window = MainWindow(cfg, _session(), None)
    # 未启用项默认不勾选，但复选框允许手工点击。
    assert "arm.aging" not in window.checked
    assert "arm.pretest" in window.checked
    row = window._row_of("arm.aging")
    table = _table(window, "arm.aging")
    item = table.item(row, 0)
    assert item.flags() & Qt.ItemIsUserCheckable
    assert item.checkState() == Qt.Unchecked
    assert table.item(row, 4).text() == "未启用"

    # 手工勾选 = 本次强制启用。
    window.item_tabs.setCurrentWidget(table)
    item.setCheckState(Qt.Checked)
    assert "arm.aging" in window.checked
    assert "arm.aging" in window._start_ids()
    assert table.item(row, 4).text() == "手动启用"

    item.setCheckState(Qt.Unchecked)
    assert "arm.aging" not in window.checked
    assert "arm.aging" not in window._start_ids()

    # 全选覆盖所有页的所有脚本；未启用项按「手动启用」纳入。
    window._set_all_checked(True)
    assert "arm.aging" in window.checked
    table = _table(window, "arm.aging")
    row = window._row_of("arm.aging")
    assert table.item(row, 4).text() == "手动启用"
    window._set_all_checked(False)
    assert not window.checked
    table = _table(window, "arm.aging")
    row = window._row_of("arm.aging")
    assert table.item(row, 0).checkState() == Qt.Unchecked
    assert table.item(row, 4).text() == "未启用"


def test_lifecycle_rows_are_fixed_and_update_status(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    window = MainWindow(cfg, _session(), None)

    for item_id in ("arm.lifecycle_activate", "arm.lifecycle_erase"):
        row = window._row_of(item_id)
        assert row >= 0
        check = _table(window, item_id).item(row, 0)
        assert not (check.flags() & Qt.ItemIsUserCheckable)
        assert check.checkState() == Qt.Checked
        assert item_id not in window.checked
        assert item_id not in window._start_ids()
        assert "自动" in _table(window, item_id).item(row, 3).text()

    # 不可通过上移/下移挪动固定行。
    first = window.order[0]
    window.item_tabs.setCurrentWidget(_table(window, first))
    _table(window, first).selectRow(window._row_of(first))
    window._move_selected(1)
    assert window.order[0] == first

    # run_pre/run_post 事件实时改固定行状态。
    window._on_event({"t": "run_pre_start"})
    assert window.status["arm.lifecycle_activate"][0] == "running"
    window._on_event({"t": "run_pre_end", "ok": True, "detail": "已激活"})
    assert window.status["arm.lifecycle_activate"] == ("pass", "已激活")
    window._on_event({"t": "run_post_end", "ok": False, "detail": "DFU 失败"})
    assert window.status["arm.lifecycle_erase"] == ("fail", "DFU 失败")

    # run_end 里的 pre/post 兜底同步；缺失时标跳过。
    window._on_event({"t": "run_end", "pre": {"ok": True, "detail": "ok"},
                      "post": None})
    assert window.status["arm.lifecycle_activate"][0] == "pass"
    assert window.status["arm.lifecycle_erase"][0] == "skip"


def test_description_is_shown_when_idle(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    cfg.disabled_items = ["arm.aging"]
    window = MainWindow(cfg, _session(), None)
    row = window._row_of("arm.zero_g")
    text = _table(window, "arm.zero_g").item(row, 5).text()
    assert "零重力" in text
    row = window._row_of("arm.aging")
    assert "本工位未启用" in _table(window, "arm.aging").item(row, 5).text()


def test_items_allow_marks_other_items_disabled(qt_app):
    cfg = load_config()
    cfg.items_allow = ["arm.pretest"]
    window = MainWindow(cfg, _session(), None)
    # 列表仍显示全部脚本，只是非本工位允许的项标为未启用。
    assert "arm.aging" in window.specs
    assert window._is_disabled("arm.aging")
    assert not window._is_disabled("arm.pretest")
    assert "items_allow" in window._disabled_reason("arm.aging")


def test_start_asks_environment_once_and_can_be_cancelled(qt_app, monkeypatch):
    cfg = load_config()
    cfg.items_allow = []
    window = MainWindow(cfg, _session(), None)
    asked = []
    enabled_in_dialog = []

    def _question(_parent, title, text, *_args):
        asked.append((title, text))
        enabled_in_dialog.append(window.btn_start.isEnabled())
        return QMessageBox.No

    monkeypatch.setattr(QMessageBox, "question", _question)
    window.serial_edit.setText("SN-TEST")
    window._on_start()

    assert len(asked) == 1, "开始测试只应提醒一次"
    title, text = asked[0]
    assert title == "开始测试"
    assert "急停" in text and "无障碍" in text
    # 确认框出现时按钮已经变灰，不能再点第二次。
    assert enabled_in_dialog == [False]
    assert not window._busy, "取消后不应开始运行"
    assert window.btn_start.isEnabled(), "取消后按钮应恢复"


def test_start_requires_arm_serial(qt_app, monkeypatch):
    cfg = load_config()
    cfg.items_allow = []
    window = MainWindow(cfg, _session(), None)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda *args, **kwargs: warnings.append(args)))
    window.serial_edit.clear()
    window._on_start()

    assert warnings, "没有机械臂编号时应提示"
    assert "机械臂编号" in str(warnings[0])
    assert not window._busy, "没有编号不应开始运行"
    assert window.btn_start.isEnabled()


def test_start_runs_only_the_current_tab(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    window = MainWindow(cfg, _session(), None)
    groups = window._grouped_ids()

    # 所有页里默认可用的项都勾选；运行列表只包含当前页里的可用项。
    enabled = {i for i in window.order
               if not window._is_disabled(i)
               and not window.specs[i].get("fixed")}
    assert window.checked == enabled

    for group in groups:
        window.item_tabs.setCurrentWidget(window.item_tables[group])
        expected = {i for i in groups[group]
                    if not window._is_disabled(i)
                    and not window.specs[i].get("fixed")}
        assert set(window._start_ids()) == expected
        assert not ({"arm.lifecycle_activate",
                     "arm.lifecycle_erase"} & set(window._start_ids()))


def test_groups_are_tabs_named_after_script_directories(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    window = MainWindow(cfg, _session(), None)
    groups = window._grouped_ids()
    assert "arm" in groups
    assert "ee" not in groups

    labels = [window.item_tabs.tabText(i)
              for i in range(window.item_tabs.count())]
    assert any(text.startswith("arm（") for text in labels)
    # 每个 tab 页里就是该目录下的脚本。
    for group, ids in groups.items():
        assert window.item_tables[group].rowCount() == len(ids)


def test_lifecycle_buttons_disabled_in_fake_mode(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    cfg.fake = True
    window = MainWindow(cfg, _session(), None, fake=True)
    assert not window.btn_activate.isEnabled()
    assert not window.btn_erase.isEnabled()


def test_lifecycle_buttons_gray_out_when_busy(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    cfg.fake = False
    window = MainWindow(cfg, _session(), None)
    assert window.btn_activate.isEnabled()
    assert window.btn_erase.isEnabled()
    window._set_busy(True)
    assert not window.btn_activate.isEnabled()
    assert not window.btn_erase.isEnabled()
    window._set_busy(False)
    assert window.btn_activate.isEnabled()
    assert window.btn_erase.isEnabled()


def test_lifecycle_button_cancel_does_not_start(qt_app, monkeypatch):
    import nexform_bench.lifecycle as lifecycle

    monkeypatch.setattr(
        lifecycle, "build_hooks",
        lambda **kw: ((lambda emit: {"ok": True}), ) * 2)
    monkeypatch.setattr(
        QMessageBox, "question",
        staticmethod(lambda *_a, **_k: QMessageBox.No))

    cfg = load_config()
    cfg.items_allow = []
    cfg.fake = False
    window = MainWindow(cfg, _session(), None)
    window._on_lifecycle("erase")
    assert window._lifecycle_running is False
    assert window._lifecycle_worker is None


def test_lifecycle_worker_updates_fixed_row(qt_app, monkeypatch):
    import nexform_bench.lifecycle as lifecycle

    def hook(emit):
        emit({"t": "log", "level": "info", "text": "stub line"})
        return {"ok": True, "detail": "stub ok"}

    monkeypatch.setattr(lifecycle, "build_hooks", lambda **kw: (hook, hook))
    monkeypatch.setattr(
        QMessageBox, "question",
        staticmethod(lambda *_a, **_k: QMessageBox.Yes))

    cfg = load_config()
    cfg.items_allow = []
    cfg.fake = False
    window = MainWindow(cfg, _session(), None)
    window._on_lifecycle("activate")
    worker = window._lifecycle_worker
    assert worker is not None
    assert worker.wait(5000)
    for _ in range(50):
        qt_app.processEvents()
        if not window._lifecycle_running:
            break
    assert window._lifecycle_running is False
    assert window._lifecycle_worker is None
    assert window.status["arm.lifecycle_activate"] == ("pass", "stub ok")


def test_maintenance_buttons_gray_out_when_busy(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    cfg.fake = False
    window = MainWindow(cfg, _session(), None)
    assert window.btn_clear_faults.isEnabled()
    assert window.btn_reset_faults.isEnabled()
    window._set_busy(True)
    assert not window.btn_clear_faults.isEnabled()
    assert not window.btn_reset_faults.isEnabled()
    window._set_busy(False)
    assert window.btn_clear_faults.isEnabled()
    assert window.btn_reset_faults.isEnabled()


def test_maintenance_buttons_gray_out_in_fake_mode(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    cfg.fake = True
    window = MainWindow(cfg, _session(), None)
    assert not window.btn_clear_faults.isEnabled()
    assert not window.btn_reset_faults.isEnabled()
    assert not window.fault_page.btn_snapshot.isEnabled()
    # fake 只是不碰硬件；执行框架本身必须可用（--fake 演示/离线验证）。
    assert window.btn_start.isEnabled()
    assert window.btn_refresh.isEnabled()
    window.deleteLater()


def test_zero_g_toggle_and_gating(qt_app, tmp_path, monkeypatch):
    """手工零重力按钮：进入/退出切换，活动期间其它动作置灰。"""
    import nexform_bench.app.main_window as mw

    cfg = load_config()
    cfg.items_allow = []
    cfg.write_root = tmp_path
    window = MainWindow(cfg, _session(), None)
    window.ask_start_confirmation = False

    calls = {}

    class _Sig:
        def connect(self, *_args):
            pass

    class StubWorker:
        def __init__(self, parent=None):
            self.sig_started = _Sig()
            self.sig_stopped = _Sig()
            self.sig_failed = _Sig()
            self.finished = _Sig()

        def start(self):
            calls["start"] = True

        def request_stop(self):
            calls["stop"] = True

        def isRunning(self):
            return False

        def deleteLater(self):
            pass

    monkeypatch.setattr(mw, "ZeroGWorker", StubWorker)

    assert window.btn_zero_g.text() == "进入零重力"
    assert window.btn_zero_g.isEnabled()

    window._on_zero_g_toggle()
    assert calls.get("start") is True
    assert window._zero_g_running is True
    assert window.btn_start.isEnabled() is False

    window._on_zero_g_started("/dev/fake")
    assert window._zero_g_active is True
    assert window.btn_zero_g.text() == "退出零重力"
    assert window.btn_zero_g.isEnabled() is True

    window._on_zero_g_toggle()
    assert calls.get("stop") is True
    assert window._zero_g_stopping is True
    assert window.btn_zero_g.isEnabled() is False

    window._on_zero_g_stopped("退出")
    assert window._zero_g_running is False
    assert window.btn_zero_g.text() == "进入零重力"
    assert window.btn_zero_g.isEnabled() is True
