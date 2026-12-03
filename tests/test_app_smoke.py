from __future__ import annotations

from types import SimpleNamespace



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
    assert "ee.finalizer" in ids
    # 每个目录一个 tab 页；所有页的行数加起来等于测试项数。
    assert sum(table.rowCount() for table in window.item_tables.values()) == len(
        window.order)
    assert window._row_of("arm.pretest") >= 0
    # 所有 Tab 页里，默认可用的项都勾选。
    enabled = {i for i in window.order if not window._is_disabled(i)}
    assert window.checked == enabled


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
    cfg.disabled_items = ["ee.*"]
    window = MainWindow(cfg, _session(), None)
    # 未启用项默认不勾选，但复选框允许手工点击。
    assert "ee.finalizer" not in window.checked
    assert "arm.pretest" in window.checked
    row = window._row_of("ee.finalizer")
    table = _table(window, "ee.finalizer")
    item = table.item(row, 0)
    assert item.flags() & Qt.ItemIsUserCheckable
    assert item.checkState() == Qt.Unchecked
    assert table.item(row, 4).text() == "未启用"

    # 手工勾选 = 本次强制启用。
    window.item_tabs.setCurrentWidget(table)
    item.setCheckState(Qt.Checked)
    assert "ee.finalizer" in window.checked
    assert "ee.finalizer" in window._start_ids()
    assert table.item(row, 4).text() == "手动启用"

    item.setCheckState(Qt.Unchecked)
    assert "ee.finalizer" not in window.checked
    assert "ee.finalizer" not in window._start_ids()

    # 全选覆盖所有页的所有脚本；未启用项按「手动启用」纳入。
    window._set_all_checked(True)
    assert "ee.finalizer" in window.checked
    table = _table(window, "ee.finalizer")
    row = window._row_of("ee.finalizer")
    assert table.item(row, 4).text() == "手动启用"
    window._set_all_checked(False)
    assert not window.checked
    table = _table(window, "ee.finalizer")
    row = window._row_of("ee.finalizer")
    assert table.item(row, 0).checkState() == Qt.Unchecked
    assert table.item(row, 4).text() == "未启用"


class _RunClient:
    def __init__(self):
        self.sent = []

    def send(self, payload):
        self.sent.append(dict(payload))


def test_number_ask_uses_double_dialog(qt_app, monkeypatch):
    """人工读数（千分表）走数字输入框，取消时回 None。"""
    from PyQt5.QtWidgets import QInputDialog

    cfg = load_config()
    cfg.items_allow = []
    window = MainWindow(cfg, _session(), None)
    client = _RunClient()
    window.run_client = client

    monkeypatch.setattr(QInputDialog, "getDouble",
                        staticmethod(lambda *a, **k: (1.25, True)))
    window._handle_ask({
        "kind": "number", "item": "arm.repeat", "ask_id": "ask-1",
        "question": "千分表读数", "default": 0.0,
        "number": {"minimum": -10.0, "maximum": 10.0,
                   "decimals": 3, "unit": "mm"},
    })
    assert client.sent[-1]["value"] == 1.25

    monkeypatch.setattr(QInputDialog, "getDouble",
                        staticmethod(lambda *a, **k: (0.0, False)))
    window._handle_ask({
        "kind": "number", "item": "arm.repeat", "ask_id": "ask-2",
        "question": "千分表读数", "default": 0.0,
        "number": {"minimum": -10.0, "maximum": 10.0,
                   "decimals": 3, "unit": "mm"},
    })
    assert client.sent[-1]["value"] is None


def test_description_is_shown_when_idle(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    window = MainWindow(cfg, _session(), None)
    row = window._row_of("arm.zero_g")
    text = _table(window, "arm.zero_g").item(row, 5).text()
    assert "零重力" in text
    row = window._row_of("ee.finalizer")
    assert "本工位未启用" in _table(window, "ee.finalizer").item(row, 5).text()


def test_items_allow_marks_other_groups_disabled(qt_app):
    cfg = load_config()
    cfg.items_allow = ["arm.*"]
    window = MainWindow(cfg, _session(), None)
    # 列表仍显示全部脚本，只是非本工位的项标为未启用。
    assert "ee.finalizer" in window.specs
    assert window._is_disabled("ee.finalizer")
    assert not window._is_disabled("arm.pretest")
    assert "items_allow" in window._disabled_reason("ee.finalizer")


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
    enabled = {i for i in window.order if not window._is_disabled(i)}
    assert window.checked == enabled

    for group in ("arm", "ee"):
        window.item_tabs.setCurrentWidget(window.item_tables[group])
        expected = {i for i in groups[group] if not window._is_disabled(i)}
        assert set(window._start_ids()) == expected


def test_groups_are_tabs_named_after_script_directories(qt_app):
    cfg = load_config()
    cfg.items_allow = []
    window = MainWindow(cfg, _session(), None)
    groups = window._grouped_ids()
    assert "arm" in groups
    assert "ee" in groups

    labels = [window.item_tabs.tabText(i)
              for i in range(window.item_tabs.count())]
    assert any(text.startswith("arm（") for text in labels)
    assert any(text.startswith("ee（") for text in labels)
    # 每个 tab 页里就是该目录下的脚本。
    for group, ids in groups.items():
        assert window.item_tables[group].rowCount() == len(ids)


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
