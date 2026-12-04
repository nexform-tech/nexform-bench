# -*- coding: utf-8 -*-
"""运行历史：按日期 / 测试项 / 脚本查本地台账，直接跳到那次运行的目录。

台账是 `logs/index.jsonl`；每次运行的 `run.json`、`events.jsonl` 与
`items/NN_<测试项>.log` 都在对应日期目录下。
"""
from __future__ import annotations

from pathlib import Path
from typing import List

from PyQt5.QtCore import QUrl
from PyQt5.QtGui import QColor, QDesktopServices
from PyQt5.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout,
)

from ..ledger import store

RESULT_TEXT = {"pass": "通过", "fail": "失败", "aborted": "中止"}
RESULT_COLOR = {"pass": "#1a7f37", "fail": "#c0392b", "aborted": "#a15c00"}


class HistoryDialog(QDialog):
    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.rows: List[dict] = []
        self.visible_rows: List[dict] = []

        self.setWindowTitle("运行历史")
        self.resize(980, 560)
        self._build_ui()
        self.refresh()

    # ── 界面 ────────────────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(8)

        filters = QHBoxLayout()
        filters.addWidget(QLabel("日期"))
        self.ed_date = QLineEdit()
        self.ed_date.setPlaceholderText("2026-11-29（留空 = 全部）")
        self.ed_date.setFixedWidth(180)
        self.ed_date.textChanged.connect(self._apply_filters)
        filters.addWidget(self.ed_date)

        filters.addWidget(QLabel("机械臂"))
        self.ed_serial = QLineEdit()
        self.ed_serial.setPlaceholderText("编号片段（留空 = 全部）")
        self.ed_serial.setFixedWidth(160)
        self.ed_serial.textChanged.connect(self._apply_filters)
        filters.addWidget(self.ed_serial)

        filters.addWidget(QLabel("测试项"))
        self.cb_item = QComboBox()
        self.cb_item.addItem("全部")
        self.cb_item.setMinimumWidth(180)
        self.cb_item.currentTextChanged.connect(self._apply_filters)
        filters.addWidget(self.cb_item)

        filters.addWidget(QLabel("脚本"))
        self.ed_script = QLineEdit()
        self.ed_script.setPlaceholderText("脚本名或路径片段")
        self.ed_script.textChanged.connect(self._apply_filters)
        filters.addWidget(self.ed_script, 1)

        filters.addWidget(QLabel("结果"))
        self.cb_result = QComboBox()
        self.cb_result.addItems(["全部", "通过", "失败", "中止"])
        self.cb_result.currentTextChanged.connect(self._apply_filters)
        filters.addWidget(self.cb_result)
        outer.addLayout(filters)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            ["时间", "机械臂", "运行", "操作员", "结果", "台架", "测试项", "脚本"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        for column in range(6):
            header.setSectionResizeMode(column, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.Interactive)
        header.setSectionResizeMode(7, QHeaderView.Stretch)
        self.table.setColumnWidth(6, 220)
        self.table.itemDoubleClicked.connect(lambda _item: self._open_run_dir())
        outer.addWidget(self.table, 1)

        bottom = QHBoxLayout()
        self.lbl_count = QLabel("")
        self.lbl_count.setStyleSheet("color:#555;")
        bottom.addWidget(self.lbl_count, 1)
        btn_refresh = QPushButton("刷新")
        btn_refresh.clicked.connect(self.refresh)
        bottom.addWidget(btn_refresh)
        btn_dir = QPushButton("打开运行目录")
        btn_dir.clicked.connect(self._open_run_dir)
        bottom.addWidget(btn_dir)
        btn_record = QPushButton("查看 run.json")
        btn_record.clicked.connect(self._open_run_json)
        bottom.addWidget(btn_record)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.accept)
        bottom.addWidget(btn_close)
        outer.addLayout(bottom)

    # ── 数据 ────────────────────────────────────────────────────────────────
    def refresh(self) -> None:
        self.rows = list(store.read_index(self.cfg))
        self.rows.reverse()                    # 新的在上
        items = sorted({str(i) for row in self.rows
                        for i in (row.get("item_ids") or [])})
        current = self.cb_item.currentText()
        self.cb_item.blockSignals(True)
        self.cb_item.clear()
        self.cb_item.addItem("全部")
        self.cb_item.addItems(items)
        if current in items or current == "全部":
            self.cb_item.setCurrentText(current)
        self.cb_item.blockSignals(False)
        self._apply_filters()

    def _apply_filters(self, *_args) -> None:
        date = self.ed_date.text().strip()
        serial = self.ed_serial.text().strip().lower()
        script = self.ed_script.text().strip().lower()
        item = self.cb_item.currentText()
        result = self.cb_result.currentText()
        rows = []
        for row in self.rows:
            if date and date not in str(row.get("date") or ""):
                continue
            if serial and serial not in str(row.get("device_serial") or "").lower():
                continue
            if item and item != "全部" and item not in (row.get("item_ids") or []):
                continue
            if script and not any(script in str(p).lower()
                                  for p in (row.get("scripts") or [])):
                continue
            if result != "全部" and RESULT_TEXT.get(
                    str(row.get("result") or ""), "") != result:
                continue
            rows.append(row)
        self.visible_rows = rows
        self._render(rows)
        self.lbl_count.setText(f"共 {len(rows)} 次运行（台账共 {len(self.rows)} 次）")

    def _render(self, rows: List[dict]) -> None:
        self.table.setRowCount(0)
        for index, row in enumerate(rows):
            self.table.insertRow(index)
            result = str(row.get("result") or "")
            cells = [
                str(row.get("ts") or ""),
                str(row.get("device_serial") or ""),
                str(row.get("run_id") or ""),
                str(row.get("tester") or ""),
                RESULT_TEXT.get(result, result or "?"),
                str(row.get("host_id") or ""),
                "、".join(row.get("item_ids") or []),
                "\n".join(Path(str(p)).name for p in (row.get("scripts") or [])),
            ]
            for column, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                cell.setToolTip("\n".join(str(p) for p in (row.get("scripts") or []))
                                if column == 7 else text)
                if column == 4:
                    color = RESULT_COLOR.get(result)
                    if color:
                        cell.setForeground(QColor(color))
                self.table.setItem(index, column, cell)

    # ── 动作 ────────────────────────────────────────────────────────────────
    def _selected_row(self):
        row = self.table.currentRow()
        if 0 <= row < len(self.visible_rows):
            return self.visible_rows[row]
        return None

    def _run_dir_of(self, row: dict) -> Path:
        if row.get("run_dir"):
            return Path(str(row["run_dir"]))
        return (Path(self.cfg.logs_dir) / str(row.get("date") or "")
                / str(row.get("run_id") or ""))

    def _open_run_dir(self) -> None:
        row = self._selected_row()
        if row is None:
            QMessageBox.information(self, "未选择", "请先选中一次运行。")
            return
        path = self._run_dir_of(row)
        if not path.is_dir():
            QMessageBox.warning(self, "目录不存在", str(path))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _open_run_json(self) -> None:
        row = self._selected_row()
        if row is None:
            QMessageBox.information(self, "未选择", "请先选中一次运行。")
            return
        path = self._run_dir_of(row) / "run.json"
        if not path.is_file():
            QMessageBox.warning(self, "文件不存在", str(path))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
