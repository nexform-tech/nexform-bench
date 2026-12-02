from __future__ import annotations

from types import SimpleNamespace



from PyQt5.QtCore import Qt  # noqa: E402

from nexform_bench.app.main_window import MainWindow  # noqa: E402
from nexform_bench.config import load_config  # noqa: E402


def _session():
    return SimpleNamespace(username="tester", display_name="产线演示账号",
                           token="t", is_admin=False)


def test_main_window_lists_demo_items(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    window = MainWindow(cfg, _session(), None)
    ids = [window.specs[i]["id"] for i in window.order]
    assert "demo.hello" in ids
    assert "demo.finalizer" in ids
    assert window.table.rowCount() == len(window.order)
    enabled = {i for i in window.order if not window._is_disabled(i)}
    assert window.checked == enabled


def test_order_can_be_changed(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    window = MainWindow(cfg, _session(), None)
    target = "demo.hello"
    before = window.order.index(target)
    window.table.selectRow(before)
    window._move_selected(1)
    assert window.order.index(target) == before + 1
    assert window.table.item(before + 1, 1).data(Qt.UserRole) == target


def test_checkbox_selection_drives_start_list(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    window = MainWindow(cfg, _session(), None)
    row = window.order.index("demo.hello")
    item = window.table.item(row, 0)
    item.setCheckState(Qt.Unchecked)
    assert "demo.hello" not in window.checked
    item.setCheckState(Qt.Checked)
    assert "demo.hello" in window.checked


def test_disabled_items_are_not_selectable(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    cfg.disabled_items = ["ee.*"]
    window = MainWindow(cfg, _session(), None)
    assert "ee.finalizer" not in window.checked
    assert "arm.pretest" in window.checked
    row = window.order.index("ee.finalizer")
    assert not (window.table.item(row, 0).flags() & Qt.ItemIsUserCheckable)
    assert window.table.item(row, 4).text() == "未启用"
    window._set_all_checked(True)
    assert "ee.finalizer" not in window.checked


def test_description_is_shown_when_idle(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    window = MainWindow(cfg, _session(), None)
    row = window.order.index("arm.zero_g")
    text = window.table.item(row, 5).text()
    assert "零重力" in text
    row = window.order.index("ee.finalizer")
    assert "本工位未启用" in window.table.item(row, 5).text()


def test_items_allow_filters_to_arm(qt_app):
    cfg = load_config()
    cfg.items_allow = ["arm.*"]
    window = MainWindow(cfg, _session(), None)
    assert window.order
    assert all(item_id.startswith("arm.") for item_id in window.order)
    assert "demo.hello" not in window.specs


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
