# -*- coding: utf-8 -*-
"""故障页 —— 压力测试中一屏回答「哪根轴、为什么、怎么办」。

数据来源有两条，事件字段形状相同（`t="arm_state"`）：

* **运行中**：子进程 `items/_common/bench_hw.py` 在机械臂会话里采样状态，
  通过 `arm_state` 事件推给上位机（运行器子进程持有 USB CDC，上位机不能抢）；
* **空闲时**：本页「读取一次」或顶部维护动作完成后，`maintenance.py` 只读连一次。

本页不自己判断故障；**轴故障**的原因与处置来自 SDK 的 `describe_fault()`。
整臂掉线刚性持位（`DROP_R_*`）与轴故障原因（`FAULT_R_*`）是两个枚举，
按固件定义单独映射。旧固件没有原因码时只显示「断轴 / 原因不可知」。
"""
from __future__ import annotations

import datetime as _dt
import json

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QBrush, QColor
from PyQt5.QtWidgets import (QApplication, QFrame, QGroupBox, QHBoxLayout,
                             QHeaderView, QLabel, QPlainTextEdit, QPushButton,
                             QScrollArea, QTableWidget, QTableWidgetItem,
                             QVBoxLayout, QWidget)

_SDK_READY = False


def _fault_text(reason: int):
    """`reason` -> `(title, action)`；SDK 不可用时降级，不抛。"""
    global _SDK_READY
    if not _SDK_READY:
        try:
            from ..maintenance import ensure_sdk_paths
            ensure_sdk_paths()
        except Exception:                        # noqa: BLE001
            pass
        _SDK_READY = True
    try:
        import litearm
        text = litearm.describe_fault(int(reason))
        return str(text.title), str(text.action)
    except Exception:                            # noqa: BLE001 —— 老 SDK / 未导出
        return f"原因 {int(reason)}", ""


#: 整臂掉线刚性持位的首次原因（固件 `DROP_R_*`）—— **与 `FAULT_R_*` 是两个枚举**：
#: 1 位恰好同名，2 位（电机自保护失能）与 FAULT_R 2（位置越软限位）语义完全不同，
#: 所以这里不能借 `describe_fault()`。
_DROP_TEXT = {
    0: "无",
    1: ("CAN 反馈丢失（整臂刚性持位）",
        "检查 CAN 线与端子 → 检查驱动供电 → 复位后重新使能"),
    2: ("电机自保护失能（整臂刚性持位）",
        "检查 CAN 单向断与驱动供电 → 复位"),
}


def _drop_text(reason: int) -> str:
    reason = int(reason)
    hit = _DROP_TEXT.get(reason)
    if hit is None:
        return f"原因 {reason}"
    return hit if isinstance(hit, str) else hit[0]


def _hms() -> str:
    return _dt.datetime.now().strftime("%H:%M:%S")


class FaultPage(QWidget):
    """当前故障 + 逐轴原因/处置 + 本次运行的事件历史。"""

    sig_maintenance = pyqtSignal(str)    # "clear_faults" / "reset"
    sig_snapshot = pyqtSignal()          # 空闲时只读连一次

    def __init__(self, parent=None):
        super().__init__(parent)
        self._last: dict = {}
        self._online = False
        self._run_active = False
        self._last_seen = ""
        self._seen: set = set()
        self._prev_axes: tuple = ()
        self._global_fault = False
        self._busy_snapshot = False

        self.head = QLabel("未连接")
        self.head.setStyleSheet(
            "font-size:15px;font-weight:bold;color:#888888;")
        self.detail = QLabel("运行中会实时显示；空闲时可点「读取一次」。")
        self.detail.setStyleSheet("color:#555555;")

        head_box = QVBoxLayout()
        head_box.addWidget(self.head)
        head_box.addWidget(self.detail)
        g_head = QGroupBox("当前状态")
        g_head.setLayout(head_box)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["轴", "状态", "原因", "处置"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.NoSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.setMinimumHeight(250)          # 7 轴一屏可见
        g_table = QGroupBox("逐轴故障")
        table_box = QVBoxLayout(g_table)
        table_box.addWidget(self.table)

        self.hist = QPlainTextEdit()
        self.hist.setReadOnly(True)
        self.hist.setMaximumBlockCount(300)
        self.hist.setPlaceholderText("本次运行内新出现/解除的故障会按时间记录在这里")
        g_hist = QGroupBox("事件历史")
        hist_box = QVBoxLayout(g_hist)
        hist_box.addWidget(self.hist)

        self.btn_clear = QPushButton("清故障 clear_faults")
        self.btn_reset = QPushButton("复位 reset")
        self.btn_snapshot = QPushButton("读取一次")
        self.btn_snapshot.setToolTip(
            "空闲时只读连接一次机械臂（不使能、不动作）；运行中不可用")
        self.btn_copy = QPushButton("复制故障信息")
        self.btn_clear.clicked.connect(
            lambda: self.sig_maintenance.emit("clear_faults"))
        self.btn_reset.clicked.connect(
            lambda: self.sig_maintenance.emit("reset"))
        self.btn_snapshot.clicked.connect(self.sig_snapshot.emit)
        self.btn_copy.clicked.connect(self._copy)

        buttons = QHBoxLayout()
        buttons.addWidget(self.btn_clear)
        buttons.addWidget(self.btn_reset)
        buttons.addWidget(self.btn_snapshot)
        buttons.addWidget(self.btn_copy)
        buttons.addStretch(1)

        # 内容放进滚动区：底部面板被分栏压矮时滚动，不把整窗的最小高度顶上去。
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addWidget(g_head)
        lay.addWidget(g_table, 1)
        lay.addWidget(g_hist, 1)
        lay.addLayout(buttons)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(inner)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        self.set_controls(can_maintain=False, can_snapshot=False)

    # ── 外部状态 ────────────────────────────────────────────────────────────
    def set_controls(self, *, can_maintain: bool, can_snapshot: bool) -> None:
        """按钮可用性由主窗口统一裁决（与顶栏维护按钮同源）。"""
        self.btn_clear.setEnabled(bool(can_maintain))
        self.btn_reset.setEnabled(bool(can_maintain))
        self.btn_snapshot.setEnabled(bool(can_snapshot)
                                     and not self._busy_snapshot)

    def set_snapshot_running(self, running: bool) -> None:
        self._busy_snapshot = bool(running)
        self.btn_snapshot.setText("读取中…" if running else "读取一次")

    def start_run(self) -> None:
        """新一次运行开始：清空历史，保留控件状态。"""
        self._last = {}
        self._online = False
        self._last_seen = ""
        self._seen.clear()
        self._prev_axes = ()
        self._global_fault = False
        self._run_active = True
        self.hist.clear()
        self._render()

    def set_run_active(self, active: bool) -> None:
        self._run_active = bool(active)
        self._render()

    def add_event(self, text: str) -> None:
        self.hist.appendPlainText(f"{_hms()}  {text}")

    def update_event(self, event: dict) -> None:
        """消费一条 `arm_state` 事件（运行中的采样或空闲时的只读快照）。"""
        if not isinstance(event, dict):
            return
        if not bool(event.get("online", True)):
            self._online = False
            self._render()
            return
        self._last = dict(event)
        self._online = True
        self._last_seen = _hms()
        self._record_history(self._last)
        self._render()

    # ── 渲染 ────────────────────────────────────────────────────────────────
    def _render(self) -> None:
        ev = self._last
        if not ev:
            if self._run_active:
                self.head.setText("等待机械臂状态…")
                self.head.setStyleSheet(
                    "font-size:15px;font-weight:bold;color:#0b64c8;")
            else:
                self.head.setText("未连接")
                self.head.setStyleSheet(
                    "font-size:15px;font-weight:bold;color:#888888;")
            self.detail.setText("运行中会实时显示；空闲时可点「读取一次」。")
            self.table.setRowCount(0)
            return

        axes = [int(x) for x in (ev.get("fault_axes") or [])]
        flags = [str(x) for x in (ev.get("flag_names") or [])]
        global_fault = (int(ev.get("mode") or 0) == 6
                        or bool(int(ev.get("flags") or 0) & 1))
        if axes:
            names = "、".join(f"J{i + 1}" for i in axes)
            self.head.setText(f"故障锁存：{names}")
            self.head.setStyleSheet(
                "font-size:15px;font-weight:bold;color:#c0392b;")
        elif global_fault:
            self.head.setText("故障锁存：急停 / FAULT 位")
            self.head.setStyleSheet(
                "font-size:15px;font-weight:bold;color:#c0392b;")
        else:
            self.head.setText("无故障")
            self.head.setStyleSheet(
                "font-size:15px;font-weight:bold;color:#1a7f37;")

        drop = int(ev.get("drop_hold_reason") or 0)
        drop_text = _drop_text(drop)
        parts = [
            f"模式 {ev.get('mode_name') or ev.get('mode') or '—'}",
            "已使能" if ev.get("enabled") else "未使能",
            f"整臂持位：{drop_text}",
        ]
        if flags:
            parts.append("flags=" + ",".join(flags))
        if not self._online:
            parts.append("已断开（最后一次状态）")
        elif self._run_active:
            parts.append("运行中")
        if self._last_seen:
            parts.append(f"更新 {self._last_seen}")
        self.detail.setText(" · ".join(parts))

        n = int(ev.get("n") or 0)
        reasons = [int(x) for x in (ev.get("fault_reason") or [])]
        self.table.setRowCount(n)
        for i in range(n):
            broken = bool(int(ev.get("joint_fault") or 0) & (1 << i))
            reason = reasons[i] if i < len(reasons) else 0
            if broken:
                title, action = (_fault_text(reason) if reason
                                 else ("原因不可知（旧固件 / 无详情）", ""))
                cells = (f"J{i + 1}", "断轴", title, action or "—")
                bad = True
            else:
                cells = (f"J{i + 1}", "正常", "—", "—")
                bad = False
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignCenter if col < 2 else
                                      Qt.AlignLeft | Qt.AlignVCenter)
                if bad:
                    if col == 1:                 # 状态列：红底白字
                        item.setBackground(QBrush(QColor("#8b3a3a")))
                        item.setForeground(Qt.white)
                    elif col == 0:               # 轴号：红字
                        item.setForeground(QColor("#c0392b"))
                    # 原因/处置保持默认深色（白字配白底会看不见）
                self.table.setItem(i, col, item)

    def _record_history(self, ev: dict) -> None:
        axes = tuple(int(x) for x in (ev.get("fault_axes") or []))
        reasons = [int(x) for x in (ev.get("fault_reason") or [])]
        for axis in axes:
            reason = reasons[axis] if axis < len(reasons) else 0
            key = (axis, reason)
            if key in self._seen:
                continue
            self._seen.add(key)
            detail = _fault_text(reason)[0] if reason else "断轴（原因不可知）"
            self.add_event(f"J{axis + 1} {detail}")
        for axis in self._prev_axes:
            if axis not in axes:
                self.add_event(f"J{axis + 1} 故障解除")
                # 解除后同一原因再次锁存要算新事件，不能被上一轮的 key 吞掉。
                self._seen = {key for key in self._seen if key[0] != axis}
        global_fault = (int(ev.get("mode") or 0) == 6
                        or bool(int(ev.get("flags") or 0) & 1))
        if global_fault and not self._global_fault:
            self.add_event("整臂故障：急停 / FAULT 位")
        elif not global_fault and self._global_fault:
            self.add_event("整臂故障解除")
        self._global_fault = global_fault
        self._prev_axes = axes

    def _copy(self) -> None:
        ev = self._last
        lines = [self.head.text(), self.detail.text()]
        if ev:
            n = int(ev.get("n") or 0)
            reasons = [int(x) for x in (ev.get("fault_reason") or [])]
            for i in range(n):
                broken = bool(int(ev.get("joint_fault") or 0) & (1 << i))
                if not broken:
                    continue
                reason = reasons[i] if i < len(reasons) else 0
                title, action = (_fault_text(reason) if reason
                                 else ("原因不可知", ""))
                lines.append(f"J{i + 1} 断轴 · {title}"
                             + (f" · {action}" if action else ""))
            lines += ["", json.dumps(ev, ensure_ascii=False, indent=2)]
        QApplication.clipboard().setText("\n".join(lines))
        self.add_event("故障信息已复制到剪贴板")
