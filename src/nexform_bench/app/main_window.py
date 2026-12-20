# -*- coding: utf-8 -*-
"""主窗口：只做执行框架——选脚本、排顺序、看进度、看日志、上传。

界面不认识任何具体测试项；所有测试逻辑都在 `items/**/*.py`。
"""
from __future__ import annotations

import fnmatch
import os
import threading
import time
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Dict, List, Optional

from PyQt5.QtCore import QThread, Qt, QUrl, pyqtSignal
from PyQt5.QtGui import (
    QColor, QDesktopServices, QKeySequence, QPixmap, QTextCursor,
)
from PyQt5.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog,
    QDoubleSpinBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QShortcut, QSplitter, QTabWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from ..ledger import store
from ..maintenance import ACTIONS, read_snapshot, run_action

from ..server.payloads import build_metadata, enqueue_identify_files
from . import bluetooth_status as bt
from .fault_page import FaultPage
from .model_window import DirectionDialog
from .run_client import RunClient, list_items
from .run_settings import (
    DEFAULT_DXL_BLUETOOTH, HOLD_DEFAULT, HOLD_MAX, HOLD_MIN,
    MASS_MAX, MASS_MIN, SPEED_MAX, SPEED_MIN,
    TRAJECTORY_SPEED_DEFAULT, TRAJECTORY_SPEED_MAX, TRAJECTORY_SPEED_MIN,
    criteria_config_path, hardware_config_path, read_criteria, read_hardware,
    write_runtime_criteria, write_runtime_hardware,
)

STATUS_TEXT = {
    "pending": "待执行",
    "running": "执行中",
    "pass": "通过",
    "fail": "失败",
    "skip": "跳过",
    "aborted": "中止",
    "invalid": "清单错误",
    "disabled": "未启用",
    "manual": "手动启用",
    "auto": "自动",
}
STATUS_COLOR = {
    "pending": "#666666",
    "running": "#0b64c8",
    "pass": "#1a7f37",
    "fail": "#c0392b",
    "skip": "#8a6d00",
    "aborted": "#a15c00",
    "invalid": "#c0392b",
    "disabled": "#999999",
    "manual": "#8a4b00",
    "auto": "#0b64c8",
}
LOG_COLOR = {
    "info": "#333333",
    "ok": "#1a7f37",
    "warn": "#b26a00",
    "error": "#c0392b",
}

COL_CHECK, COL_TITLE, COL_DOMAIN, COL_SCRIPT, COL_STATUS, COL_DETAIL = range(6)

#: 运行前后置在列表里的固定行：不可取消勾选，由运行器强制执行。
LIFECYCLE_ACTIVATE = "arm.lifecycle_activate"
LIFECYCLE_ERASE = "arm.lifecycle_erase"
LIFECYCLE_SPECS = (
    {
        "id": LIFECYCLE_ACTIVATE,
        "title": "激活授权（自动）",
        "domain": "arm",
        "group": "arm",
        "path": "",
        "fixed": True,
        "order": -1000,
        "description": "运行开始前自动执行：读 0x2F → 领凭据 → 0x3F 写入 → 回读；不可取消。",
    },
    {
        "id": LIFECYCLE_ERASE,
        "title": "擦除授权（自动）",
        "domain": "arm",
        "group": "arm",
        "path": "",
        "fixed": True,
        "order": 100000,
        "description": "运行结束后自动执行（停止/急停也执行）：DFU 擦 sector 6 → reset → 回读 state=0；会先失能。",
    },
)


class MaintenanceWorker(QThread):
    """一次性维护动作：清除错误 / 复位。连一次 STM32，不经过测试项运行器。"""

    sig_done = pyqtSignal(bool, str)
    sig_state = pyqtSignal(dict)

    def __init__(self, action: str, parent=None):
        super().__init__(parent)
        self.action = str(action)

    def run(self) -> None:
        try:
            info = run_action(self.action)
            self.sig_done.emit(
                True,
                f"{info['label']}完成：串口 {info['port']}，"
                f"mode={info['mode']}（{info['mode_name']}），"
                f"enabled={info['enabled']}")
            if info.get("fault"):
                self.sig_state.emit(dict(info["fault"]))
        except Exception as exc:                 # noqa: BLE001
            self.sig_done.emit(
                False, f"维护动作失败：{exc.__class__.__name__}: {exc}")


class SnapshotWorker(QThread):
    """空闲时的只读状态读取：连一次 STM32、读状态、断开。"""

    sig_done = pyqtSignal(bool, str, dict)

    def run(self) -> None:
        try:
            payload = read_snapshot()
            self.sig_done.emit(
                True,
                f"读取完成：串口 {payload.get('port')}，"
                f"mode={payload.get('mode')}（{payload.get('mode_name')}）",
                payload)
        except Exception as exc:                 # noqa: BLE001
            self.sig_done.emit(
                False, f"读取失败：{exc.__class__.__name__}: {exc}", {})


class LifecycleWorker(QThread):
    """手动激活 / 擦除：跑配置里的 lifecycle 脚本，不经过测试运行器。"""

    sig_line = pyqtSignal(str, str)          # level, text
    sig_done = pyqtSignal(str, bool, str)    # which, ok, detail

    def __init__(self, which: str, parent=None):
        super().__init__(parent)
        self.which = str(which)

    def run(self) -> None:
        try:
            from ..lifecycle import build_hooks

            pre, post = build_hooks()
            hook = pre if self.which == "activate" else post
            if hook is None:
                self.sig_done.emit(
                    self.which, False,
                    "运行前后置未启用（lifecycle 或 NEXFORM_BENCH_SKIP_LIFECYCLE）")
                return

            def emit(event) -> None:
                if isinstance(event, dict) and event.get("t") == "log":
                    self.sig_line.emit(str(event.get("level") or "info"),
                                       str(event.get("text") or ""))

            result = hook(emit) or {}
            self.sig_done.emit(self.which, bool(result.get("ok")),
                               str(result.get("detail") or ""))
        except Exception as exc:                 # noqa: BLE001
            self.sig_done.emit(
                self.which, False, f"{exc.__class__.__name__}: {exc}")


def _zero_g_sdk():
    """GUI 进程里拿 `litearm` + 本次硬件配置（端口/安装方向）。"""
    from ..activation import _import_litearm
    from ..lifecycle import load_config

    cfg = load_config() or {}
    sdk_paths = [str(value) for value in (cfg.get("sdk_paths") or [])
                 if str(value).strip()]
    return _import_litearm(sdk_paths), cfg


class ZeroGWorker(QThread):
    """手工零重力：连接 → 校验安装方向 → 必要时使能 → 进零重力并保活。

    只在线程里读写串口；退出时 `zero_g_stop` 后**不失能**（保持持位），
    急停走 SDK 的 `emergency_stop()`（它刻意绕过零重力守卫）。
    """

    sig_started = pyqtSignal(str)
    sig_stopped = pyqtSignal(str)
    sig_failed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._stop = threading.Event()
        self._estop = threading.Event()

    def request_stop(self) -> None:
        self._stop.set()

    def estop(self) -> None:
        self._estop.set()
        self._stop.set()

    def run(self) -> None:
        reason = "退出"
        arm = None
        try:
            litearm, cfg = _zero_g_sdk()
            arm_cfg = cfg.get("arm") if isinstance(cfg.get("arm"), dict) else {}
            configured = str(arm_cfg.get("port") or "").strip()
            port = (configured if configured and Path(configured).exists()
                    else (litearm.find_cdc_port() or ""))
            if not port:
                raise RuntimeError(
                    "未找到 STM32 CDC（1d50:606f）；检查 USB 线/供电，"
                    "或在 config/hardware.yaml 的 arm.port 指定")

            arm = litearm.Arm(port=port).connect()

            raw = arm_cfg.get("gravity")
            if raw:
                try:
                    want = [float(v) for v in raw]
                except (TypeError, ValueError):
                    raise RuntimeError(f"config arm.gravity 不是数值列表：{raw!r}")
                if len(want) == 3:
                    have = [float(arm.get_ff_scalar(6, k).value) for k in range(3)]
                    tol = float(arm_cfg.get("gravity_tol") or 0.5)
                    diff = max(abs(a - b) for a, b in zip(have, want))
                    if diff > tol:
                        raise RuntimeError(
                            "固件重力向量与配置安装方向不符"
                            f"（最大偏差 {diff:.2f} m/s² > {tol:g}）：零重力会朝"
                            "错误方向补偿，已拒绝。请先改正安装方向。")

            state = arm.get_state(refresh=True, timeout=1.0).value
            if not getattr(state, "enabled", False):
                arm.enable()
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    state = arm.get_state(refresh=True, timeout=1.0).value
                    if getattr(state, "enabled", False):
                        break
                    time.sleep(0.05)
                else:
                    raise RuntimeError("使能未生效（未激活/故障/急停锁存？）")

            with arm.zero_g():
                self.sig_started.emit(port)
                while not self._stop.wait(0.05):
                    pass
                if self._estop.is_set():
                    arm.emergency_stop()
                    reason = "急停"
        except Exception as exc:                 # noqa: BLE001
            self.sig_failed.emit(f"{exc.__class__.__name__}: {exc}")
            return
        finally:
            if arm is not None:
                try:
                    arm.close()
                except Exception:                # noqa: BLE001
                    pass
        self.sig_stopped.emit(reason)


class SerialLineEdit(QLineEdit):
    """机械臂编号输入框：获得焦点即全选，扫码时直接覆盖旧值。"""

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.selectAll()


class MainWindow(QMainWindow):
    def __init__(self, cfg, session, client, *, uploader=None, outbox=None,
                 fake=None):
        super().__init__()
        self.cfg = cfg
        self.session = session
        self.client = client
        self.uploader = uploader
        self.outbox = outbox
        self.fake = fake

        self.specs: Dict[str, dict] = {}
        self.order: List[str] = []
        self.checked: set = set()
        self.status: Dict[str, tuple] = {}
        self._rendering = False
        self._busy = False
        self._model_window: Optional[DirectionDialog] = None
        self._model_item = ""

        self.run_client: Optional[RunClient] = None
        self.run_id = ""
        #: 上传用 ID（UUID），与本地 run_id 解耦；服务端契约要求 UUID。
        self.client_log_id = ""
        self.run_dir: Optional[Path] = None
        self.console = None
        self.expected_ids: List[str] = []
        #: 本轮机械臂编号：开始时从输入框取一次，写进记录与上传。
        self.run_serial = ""
        self.outcome: Optional[dict] = None
        self._run_end_seen = False
        self._run_done = False
        self._first_load = True
        self._closing = False
        self._maintenance_running = False
        self._maint_worker = None
        self._snapshot_worker = None
        self._lifecycle_worker = None
        self._lifecycle_running = False
        self._zero_g_worker = None
        self._zero_g_active = False
        self._zero_g_running = False
        self._zero_g_stopping = False
        self._fault_axes: tuple = ()
        self._fault_notified = False
        #: 开始测试前统一确认一次环境（测试/自动化可置 False）。
        self.ask_start_confirmation = True
        #: 点击「开始测试」后到真正进入忙碌态之间的窗口：按钮先变灰，
        #: 防止重复点击（确认框还开着时也能挡住第二次点击）。
        self._starting = False

        self.setWindowTitle(cfg.title)
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            self.resize(max(900, min(1280, avail.width() - 80)),
                        max(600, min(860, avail.height() - 80)))
        self.setMinimumSize(820, 560)
        self._build_ui()
        self._refresh_items()
        self._apply_button_state()

    # ── 界面 ────────────────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(6)

        # 顶栏
        top = QHBoxLayout()
        title = QLabel(self.cfg.title)
        title.setStyleSheet("font-size:16px;font-weight:bold;")
        top.addWidget(title)
        profile = QLabel(f"档位：{self.cfg.profile}")
        profile.setStyleSheet(
            "color:#1b7f3b;font-weight:bold;border:1px solid #1b7f3b;"
            "border-radius:4px;padding:1px 6px;")
        top.addWidget(profile)
        station = QLabel(f"台架：{self.cfg.host_id} ｜ 型号：{self.cfg.product_model}")
        station.setStyleSheet("color:#555;")
        top.addWidget(station)
        if self.fake:
            fake = QLabel("FAKE（不碰硬件）")
            fake.setStyleSheet(
                "color:#a15c00;font-weight:bold;border:1px solid #a15c00;"
                "border-radius:4px;padding:1px 6px;")
            top.addWidget(fake)
        top.addStretch(1)
        self.lbl_run = QLabel("本次运行：—")
        self.lbl_run.setStyleSheet("color:#555;")
        self.lbl_run.setToolTip("运行目录按「日期 / 运行 id」归档，日志可定位到脚本。")
        top.addWidget(self.lbl_run)
        self.btn_activate = QPushButton("激活")
        self.btn_activate.setToolTip(
            "手动连接 STM32 读取授权；未激活时领取凭据并写入（0x3F）")
        self.btn_activate.clicked.connect(
            lambda: self._on_lifecycle("activate"))
        top.addWidget(self.btn_activate)
        self.btn_erase = QPushButton("擦除")
        self.btn_erase.setStyleSheet("color:#a15c00;font-weight:bold;")
        self.btn_erase.setToolTip(
            "失能后进 DFU 擦除授权扇区 6；擦除后必须重新激活才能再使能")
        self.btn_erase.clicked.connect(lambda: self._on_lifecycle("erase"))
        top.addWidget(self.btn_erase)
        self.btn_clear_faults = QPushButton("清除错误")
        self.btn_clear_faults.setToolTip(
            "连接 STM32 执行 clear_faults（测试运行中不可用）")
        self.btn_clear_faults.clicked.connect(
            lambda: self._on_maintenance("clear_faults"))
        top.addWidget(self.btn_clear_faults)
        self.btn_reset_faults = QPushButton("复位")
        self.btn_reset_faults.setToolTip(
            "连接 STM32 执行 reset，清除急停锁存（不会自动使能；测试运行中不可用）")
        self.btn_reset_faults.clicked.connect(
            lambda: self._on_maintenance("reset"))
        top.addWidget(self.btn_reset_faults)
        self.btn_estop = QPushButton("急停")
        self.btn_estop.setStyleSheet(
            "background:#c0392b;color:white;font-weight:bold;padding:3px 12px;")
        self.btn_estop.setToolTip("全局急停（Esc）：发给运行器，由测试项注册的安全回调执行。")
        self.btn_estop.clicked.connect(self._on_estop)
        top.addWidget(self.btn_estop)
        who = QLabel(f"操作员：{self.session.display_name}"
                     f"（{self.session.username}）")
        who.setStyleSheet("color:#555;")
        top.addWidget(who)
        outer.addLayout(top)

        # 工具条
        tools = QHBoxLayout()
        self.btn_refresh = QPushButton("刷新列表")
        self.btn_refresh.clicked.connect(self._refresh_items)
        tools.addWidget(self.btn_refresh)
        self.btn_all = QPushButton("全选")
        self.btn_all.clicked.connect(lambda: self._set_all_checked(True))
        tools.addWidget(self.btn_all)
        self.btn_none = QPushButton("全不选")
        self.btn_none.clicked.connect(lambda: self._set_all_checked(False))
        tools.addWidget(self.btn_none)
        self.btn_up = QPushButton("上移")
        self.btn_up.clicked.connect(lambda: self._move_selected(-1))
        tools.addWidget(self.btn_up)
        self.btn_down = QPushButton("下移")
        self.btn_down.clicked.connect(lambda: self._move_selected(1))
        tools.addWidget(self.btn_down)
        tools.addSpacing(12)
        tools.addWidget(QLabel("机械臂编号"))
        self.serial_edit = SerialLineEdit()
        self.serial_edit.setPlaceholderText("扫码或手工输入")
        self.serial_edit.setToolTip(
            "每次测试的日志都归属这个编号。可用扫码枪（相当于键盘输入）或手工录入；"
            "获得焦点时会全选旧值，扫码直接覆盖。")
        self.serial_edit.setFixedWidth(220)
        self.serial_edit.setMaxLength(64)
        seed = str(getattr(self.cfg, "device_serial", "") or "").strip()
        if seed and seed != "unknown":
            self.serial_edit.setText(seed)
        tools.addWidget(self.serial_edit)
        tools.addSpacing(12)
        self.btn_start = QPushButton("开始测试")
        self.btn_start.setStyleSheet(
            "background:#1a7f37;color:white;font-weight:bold;padding:3px 14px;")
        self.btn_start.clicked.connect(self._on_start)
        tools.addWidget(self.btn_start)
        self.btn_stop = QPushButton("停止")
        self.btn_stop.clicked.connect(self._on_stop)
        tools.addWidget(self.btn_stop)
        tools.addSpacing(8)
        self.btn_zero_g = QPushButton("进入零重力")
        self.btn_zero_g.setToolTip(
            "手工进入零重力拖动模式（保持使能、重力补偿）。进入后机械臂会变轻，"
            "请先托稳末端；再点一次退出，退出后保持当前位置。")
        self.btn_zero_g.clicked.connect(self._on_zero_g_toggle)
        tools.addWidget(self.btn_zero_g)
        tools.addStretch(1)
        self.btn_script = QPushButton("打开脚本")
        self.btn_script.clicked.connect(self._open_selected_script)
        tools.addWidget(self.btn_script)
        self.btn_history = QPushButton("运行历史")
        self.btn_history.setToolTip("按日期 / 测试项 / 脚本查本地台账")
        self.btn_history.clicked.connect(self._open_history)
        tools.addWidget(self.btn_history)
        self.btn_logs = QPushButton("打开日志目录")
        self.btn_logs.clicked.connect(self._open_run_dir)
        tools.addWidget(self.btn_logs)
        outer.addLayout(tools)

        # 运行参数：运动速度 + 末端负载（质量/质心）。
        # 开始时合并成一份运行专用 hardware.yaml 传给子进程，不动随包配置。
        params = QHBoxLayout()
        params.addWidget(QLabel("运动速度"))
        self.speed_spin = QDoubleSpinBox()
        self.speed_spin.setRange(SPEED_MIN, SPEED_MAX)
        self.speed_spin.setSingleStep(0.05)
        self.speed_spin.setDecimals(2)
        self.speed_spin.setSuffix(" ×")
        self.speed_spin.setKeyboardTracking(False)
        self.speed_spin.setToolTip(
            "movej 速度倍率（0.05–1.00）。回零/急停/方向/零重力等动作项都读 "
            "arm.speed；辨识轨迹由辨识工具自己的傅里叶参数决定。"
            "轨迹类测试项（老化/满行程）不读它，见右侧「轨迹回放速度」。"
            "0.20 为配置文件里的默认值。")
        params.addWidget(self.speed_spin)

        params.addSpacing(12)
        params.addWidget(QLabel("轨迹回放速度"))
        self.trajectory_speed_spin = QDoubleSpinBox()
        self.trajectory_speed_spin.setRange(TRAJECTORY_SPEED_MIN,
                                            TRAJECTORY_SPEED_MAX)
        self.trajectory_speed_spin.setSingleStep(0.05)
        self.trajectory_speed_spin.setDecimals(2)
        self.trajectory_speed_spin.setSuffix(" ×")
        self.trajectory_speed_spin.setKeyboardTracking(False)
        self.trajectory_speed_spin.setToolTip(
            "轨迹类测试项（老化/关节满行程）的 move_js 回放时间倍率。"
            "0.00–20.00×；1.00 = 原始时间轴；**0.00 = 自动按固件逐关节 "
            "vel_max 的上限**（老化轨迹默认约 4.49×，受 J1 限制）。"
            "正数请求也会被 vel_max 封顶。与左侧 movej 速度分开；"
            "单项 criteria 的 speed 仍可覆盖。")
        params.addWidget(self.trajectory_speed_spin)

        params.addSpacing(12)
        params.addWidget(QLabel("停稳"))
        self.hold_spin = QDoubleSpinBox()
        self.hold_spin.setRange(HOLD_MIN, HOLD_MAX)
        self.hold_spin.setSingleStep(0.5)
        self.hold_spin.setDecimals(1)
        self.hold_spin.setSuffix(" s")
        self.hold_spin.setKeyboardTracking(False)
        self.hold_spin.setToolTip(
            "重复定位精度项：每轮 movej_sync 到点后停稳多久再测"
            "（arm.repeat.hold_s，默认 10 s）。停得越久越接近热稳态。")
        params.addWidget(self.hold_spin)

        params.addSpacing(18)
        self.payload_check = QCheckBox("写入末端负载")
        self.payload_check.setToolTip(
            "勾选后把下面的质量/质心写进固件（0x28 item 4/5），每个测试项开始"
            "都会写一次；不勾选 = 保持固件当前 payload 不变。")
        self.payload_check.toggled.connect(self._on_payload_toggled)
        params.addWidget(self.payload_check)
        params.addWidget(QLabel("质量"))
        self.mass_spin = QDoubleSpinBox()
        self.mass_spin.setRange(MASS_MIN, MASS_MAX)
        self.mass_spin.setSingleStep(0.05)
        self.mass_spin.setDecimals(3)
        self.mass_spin.setSuffix(" kg")
        self.mass_spin.setKeyboardTracking(False)
        self.mass_spin.setToolTip("末端工具（夹爪/夹具/相机）的总质量，0–20 kg。")
        params.addWidget(self.mass_spin)

        params.addSpacing(12)
        params.addWidget(QLabel("质心"))
        self.com_spins: List[QDoubleSpinBox] = []
        for axis in ("x", "y", "z"):
            spin = QDoubleSpinBox()
            spin.setRange(-1.0, 1.0)
            spin.setSingleStep(0.01)
            spin.setDecimals(3)
            spin.setKeyboardTracking(False)
            spin.setToolTip(f"质心 {axis}（法兰坐标系，米），±1 m。")
            spin.setPrefix(f"{axis} ")
            spin.setFixedWidth(96)
            self.com_spins.append(spin)
            params.addWidget(spin)
        params.addWidget(QLabel("m"))
        params.addStretch(1)
        outer.addLayout(params)

        # DXL360S 蓝牙：地址由界面管理，随本次运行写进 hardware.yaml。
        bt_row = QHBoxLayout()
        bt_row.addWidget(QLabel("DXL 蓝牙"))
        self.bt_combo = QComboBox()
        self.bt_combo.setEditable(True)
        self.bt_combo.setMinimumWidth(240)
        self.bt_combo.setToolTip(
            "DXL360S 已配对的蓝牙地址（AA:BB:CC:DD:EE:FF）。"
            "在系统蓝牙面板里配对后点「刷新列表」选择；留空 = 方向检查走"
            "编码器/IMU 判据，不用蓝牙。")
        bt_row.addWidget(self.bt_combo)
        self.btn_bt_refresh = QPushButton("刷新列表")
        self.btn_bt_refresh.setToolTip("读取系统里已配对的蓝牙设备（bluetoothctl）")
        self.btn_bt_refresh.clicked.connect(self._refresh_bluetooth_devices)
        bt_row.addWidget(self.btn_bt_refresh)
        self.btn_bt_probe = QPushButton("测试连接")
        self.btn_bt_probe.setToolTip("按当前地址实际连一次 RFCOMM，然后立刻断开")
        self.btn_bt_probe.clicked.connect(self._probe_bluetooth)
        bt_row.addWidget(self.btn_bt_probe)
        self.bt_status = QLabel("未检测")
        self.bt_status.setMinimumWidth(300)
        bt_row.addWidget(self.bt_status)
        bt_row.addStretch(1)
        outer.addLayout(bt_row)
        self._load_run_settings_ui()

        self.progress = QProgressBar()
        self.progress.setMaximum(1)
        self.progress.setValue(0)
        self.progress.setFormat("未开始")
        outer.addWidget(self.progress)

        # 测试项：每个脚本目录一个 tab 页，页内是该项的脚本。
        self.item_tabs = QTabWidget()
        self.item_tabs.setTabPosition(QTabWidget.North)
        self.item_tabs.setDocumentMode(True)
        self.item_tables: Dict[str, QTableWidget] = {}

        # 日志 + 原始输出
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.raw_view = QPlainTextEdit()
        self.raw_view.setReadOnly(True)
        self.raw_view.setMaximumBlockCount(5000)
        self.fault_page = FaultPage()
        self.fault_page.sig_maintenance.connect(self._on_maintenance)
        self.fault_page.sig_snapshot.connect(self._on_snapshot)
        tabs = QTabWidget()
        tabs.addTab(self.log_view, "运行日志")
        tabs.addTab(self.raw_view, "原始输出")
        tabs.addTab(self.fault_page, "故障")
        self.tabs = tabs

        split = QSplitter(Qt.Vertical)
        split.addWidget(self.item_tabs)
        split.addWidget(tabs)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        self.split = split
        outer.addWidget(split, 1)

        # 底部上传队列
        bottom = QHBoxLayout()
        self.lbl_queue = QLabel("上传队列：—")
        self.lbl_queue.setStyleSheet("color:#555;")
        bottom.addWidget(self.lbl_queue, 1)
        self.btn_retry = QPushButton("立即重试")
        self.btn_retry.clicked.connect(self._retry_upload)
        bottom.addWidget(self.btn_retry)
        self.btn_requeue = QPushButton("重试失败项")
        self.btn_requeue.clicked.connect(self._requeue_upload)
        bottom.addWidget(self.btn_requeue)
        outer.addLayout(bottom)

        if self.uploader is not None:
            self.uploader.sig_changed.connect(self._refresh_queue)
            self.uploader.sig_report.connect(
                lambda _cid, text: self._append_log("info", "上传", text))
        self._refresh_queue()

        shortcut = QShortcut(QKeySequence(Qt.Key_Escape), self)
        shortcut.setContext(Qt.ApplicationShortcut)
        shortcut.activated.connect(self._on_estop)
        self.estop_shortcut = shortcut

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not getattr(self, "_serial_focused", False):
            self._serial_focused = True
            self._focus_serial()

    def _focus_serial(self) -> None:
        """让扫码枪直接输入到编号框；旧值全选，扫码即覆盖。"""
        if self.serial_edit.isEnabled():
            self.serial_edit.setFocus()
            self.serial_edit.selectAll()

    # ── 测试项清单 ──────────────────────────────────────────────────────────
    def _refresh_items(self, *_args) -> None:
        if self._busy:
            return
        try:
            data = list_items(self.cfg.items_dirs)
        except Exception as exc:                 # noqa: BLE001
            QMessageBox.critical(self, "无法读取测试项", str(exc))
            return
        specs = {str(s["id"]): s for s in (data.get("items") or [])}
        self._inject_fixed_specs(specs)
        errors = list(data.get("errors") or [])
        shadows = list(data.get("shadows") or [])

        old_order = [i for i in self.order if i in specs]
        new_ids = [i for i in specs if i not in old_order]
        new_ids.sort(key=lambda i: (int(specs[i].get("order") or 100), i))
        self.specs = specs
        self.order = old_order + new_ids
        self._normalize_order()
        if self._first_load:
            # 默认选中：所有 Tab 页里**可用**的脚本；未启用项不勾选。
            self.checked = {i for i in self.order
                            if not self._is_disabled(i)
                            and not self._is_fixed(i)}
            self._first_load = False
        else:
            # 刷新列表保留操作员的手动勾选（包括手动勾选的未启用项）。
            self.checked = {i for i in self.checked if i in specs}
        self.status = {i: v for i, v in self.status.items() if i in specs}
        self._render_table()

        for err in errors:
            self._append_log("error", "清单",
                             f"{err.get('path')}：{err.get('error')}")
        for shadow in shadows:
            self._append_log(
                "warn", "清单",
                f"{shadow.get('id')} 被覆盖："
                f"{shadow.get('overridden_from')} → {shadow.get('overridden_by')}")
        if errors:
            QMessageBox.warning(
                self, "测试项清单有错误",
                "以下测试项被忽略（详见运行日志）：\n" + "\n".join(
                    f"· {Path(str(e.get('path'))).name}：{e.get('error')}"
                    for e in errors[:8]))

    def _inject_fixed_specs(self, specs: Dict[str, dict]) -> None:
        """把运行前后置作为固定行插进列表；真实测试项同名时不覆盖。"""
        for spec in LIFECYCLE_SPECS:
            specs.setdefault(str(spec["id"]), dict(spec))

    def _is_fixed(self, item_id: str) -> bool:
        return bool(self.specs.get(item_id, {}).get("fixed"))

    def _make_item_table(self) -> QTableWidget:
        """一个分组页里的表格；列与交互行为对所有分组一致。"""
        table = QTableWidget(0, COL_DETAIL + 1)
        table.setHorizontalHeaderLabels(
            ["选择", "测试项", "域", "脚本", "状态", "说明"])
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.verticalHeader().setDefaultSectionSize(24)
        header = table.horizontalHeader()
        header.setSectionResizeMode(COL_CHECK, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(COL_TITLE, QHeaderView.Interactive)
        header.setSectionResizeMode(COL_DOMAIN, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(COL_SCRIPT, QHeaderView.Interactive)
        header.setSectionResizeMode(COL_STATUS, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(COL_DETAIL, QHeaderView.Stretch)
        table.setColumnWidth(COL_TITLE, 220)
        table.setColumnWidth(COL_SCRIPT, 240)
        table.itemChanged.connect(
            lambda item, t=table: self._on_item_changed(t, item))
        table.itemDoubleClicked.connect(lambda _i: self._open_selected_script())
        return table

    def _render_table(self) -> None:
        """按脚本目录动态生成 tab 页；每页一张表，页名就是目录名。"""
        selected = self._selected_id()
        # 没有选中行时也保留当前 Tab 页，避免运行时重建表格跳回第一页。
        selected_group = (self._group_of(selected) if selected
                          else self._current_group())
        self._rendering = True
        try:
            while self.item_tabs.count():
                widget = self.item_tabs.widget(0)
                self.item_tabs.removeTab(0)
                widget.deleteLater()
            self.item_tables = {}
            groups = self._grouped_ids()
            for group, ids in groups.items():
                table = self._make_item_table()
                table.setRowCount(len(ids))
                for row, item_id in enumerate(ids):
                    self._render_item_row(table, row, item_id)
                self.item_tables[group] = table
                self.item_tabs.addTab(table, f"{group}（{len(ids)}）")
            target_group = (selected_group
                            if selected_group in self.item_tables
                            else next(iter(groups), ""))
            if target_group in self.item_tables:
                self.item_tabs.setCurrentIndex(
                    list(self.item_tables).index(target_group))
                row = self._row_of_in(self.item_tables[target_group], selected)
                if row >= 0:
                    self.item_tables[target_group].selectRow(row)
        finally:
            self._rendering = False

    def _render_item_row(self, table: QTableWidget, row: int,
                         item_id: str) -> None:
        spec = self.specs[item_id]
        check = QTableWidgetItem()
        if self._is_fixed(item_id):
            # 前后置固定行：永远执行，不给勾选框。
            check.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            check.setCheckState(Qt.Checked)
            check.setToolTip("随运行自动执行，不可取消")
        elif self._is_disabled(item_id):
            # 未启用项默认不勾选，但允许操作员手工勾选强制本次运行。
            check.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable
                           | Qt.ItemIsUserCheckable)
            check.setCheckState(Qt.Checked if item_id in self.checked
                                else Qt.Unchecked)
            check.setToolTip(self._disabled_reason(item_id)
                             + "；可手工勾选强制本次运行")
        else:
            check.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable
                           | Qt.ItemIsUserCheckable)
            check.setCheckState(Qt.Checked if item_id in self.checked
                                else Qt.Unchecked)
        table.setItem(row, COL_CHECK, check)

        title = QTableWidgetItem(str(spec.get("title") or item_id))
        title.setData(Qt.UserRole, item_id)
        title.setToolTip(str(spec.get("description") or item_id))
        table.setItem(row, COL_TITLE, title)

        table.setItem(row, COL_DOMAIN,
                      QTableWidgetItem(str(spec.get("domain") or "")))

        if self._is_fixed(item_id):
            script = QTableWidgetItem("（自动）")
            script.setToolTip(str(spec.get("description") or ""))
        else:
            script = QTableWidgetItem(Path(str(spec.get("path") or "")).name)
            script.setToolTip(str(spec.get("path") or ""))
        table.setItem(row, COL_SCRIPT, script)

        if self._is_fixed(item_id):
            status, detail = self.status.get(item_id, ("auto", ""))
            if not detail:
                detail = str(spec.get("description") or "")
            self._paint_status(table, row, status, detail)
        elif self._is_disabled(item_id):
            detail = self._disabled_reason(item_id)
            if spec.get("description"):
                detail += "；" + str(spec["description"])
            self._paint_status(
                table, row,
                "manual" if item_id in self.checked else "disabled", detail)
        else:
            status, detail = self.status.get(item_id, ("pending", ""))
            if not detail and status in ("pending", "running"):
                detail = str(spec.get("description") or "")
            self._paint_status(table, row, status, detail)

    def _paint_status(self, table: QTableWidget, row: int, status: str,
                      detail: str = "") -> None:
        item = QTableWidgetItem(STATUS_TEXT.get(status, status))
        item.setForeground(Qt.black)
        color = STATUS_COLOR.get(status)
        if color:
            item.setForeground(QColor(color))
        table.setItem(row, COL_STATUS, item)
        table.setItem(row, COL_DETAIL, QTableWidgetItem(str(detail or "")))

    def _set_status(self, item_id: str, status: str, detail: str = "") -> None:
        self.status[item_id] = (status, detail)
        if item_id not in self.specs:
            return
        table = self.item_tables.get(self._group_of(item_id))
        if table is None:
            return
        row = self._row_of_in(table, item_id)
        if row < 0:
            return
        if not detail and status in ("pending", "running"):
            detail = str(self.specs.get(item_id, {}).get("description") or "")
        self._paint_status(table, row, status, detail)

    def _on_item_changed(self, table: QTableWidget,
                         item: QTableWidgetItem) -> None:
        if self._rendering or item.column() != COL_CHECK:
            return
        title = table.item(item.row(), COL_TITLE)
        if title is None:
            return
        item_id = title.data(Qt.UserRole)
        if self._is_fixed(item_id):
            return
        if item.data(Qt.CheckStateRole) == Qt.Checked:
            self.checked.add(item_id)
        else:
            self.checked.discard(item_id)
        if self._is_disabled(item_id):
            spec = self.specs.get(item_id, {})
            detail = self._disabled_reason(item_id)
            if spec.get("description"):
                detail += "；" + str(spec["description"])
            self._paint_status(
                table, item.row(),
                "manual" if item_id in self.checked else "disabled", detail)

    def _set_all_checked(self, checked: bool) -> None:
        if self._busy:
            return
        # 全选 = 所有页的所有脚本（未启用项按「手动启用」处理）；
        # 全不选 = 全部清空。两个按钮都作用于所有 Tab 页；前后置固定行不在其中。
        self.checked = ({i for i in self.order if not self._is_fixed(i)}
                        if checked else set())
        self._render_table()

    def _is_allowed(self, item_id: str) -> bool:
        """本工位启用的测试项（items_allow，glob）；空 = 全部启用。"""
        allow = list(getattr(self.cfg, "items_allow", []) or [])
        return (not allow
                or any(fnmatch.fnmatch(str(item_id), str(pattern))
                       for pattern in allow))

    def _is_disabled(self, item_id: str) -> bool:
        """不在 items_allow 或在 disabled_items 里。

        列表**始终显示全部脚本**（分组也按目录动态生成）；本工位不支持的项
        只是标为未启用，不再从列表里消失。前后置固定行不受 items_allow 影响。
        """
        if self._is_fixed(item_id):
            return False
        if not self._is_allowed(item_id):
            return True
        return any(fnmatch.fnmatch(str(item_id), str(pattern))
                   for pattern in (self.cfg.disabled_items or []))

    def _disabled_reason(self, item_id: str) -> str:
        if not self._is_allowed(item_id):
            return "本工位未启用（items_allow）"
        if any(fnmatch.fnmatch(str(item_id), str(pattern))
               for pattern in (self.cfg.disabled_items or [])):
            return "本工位未启用（disabled_items）"
        return ""

    def _group_of(self, item_id: str) -> str:
        """分组名 = 测试脚本所在目录名（动态，不硬编码）。"""
        spec = self.specs.get(item_id) or {}
        if spec.get("group"):
            return str(spec["group"])
        path = Path(str(spec.get("path") or ""))
        return path.parent.name or "未分组"

    def _grouped_ids(self) -> Dict[str, List[str]]:
        groups: Dict[str, List[str]] = {}
        for item_id in self.order:
            groups.setdefault(self._group_of(item_id), []).append(item_id)
        return groups

    def _normalize_order(self) -> None:
        """执行顺序 = 界面显示顺序：按目录分组后连续排列。"""
        groups = self._grouped_ids()
        self.order = [item_id for ids in groups.values() for item_id in ids]

    def _row_of_in(self, table: Optional[QTableWidget], item_id: str) -> int:
        if table is None:
            return -1
        for row in range(table.rowCount()):
            cell = table.item(row, COL_TITLE)
            if cell is not None and cell.data(Qt.UserRole) == item_id:
                return row
        return -1

    def _row_of(self, item_id: str) -> int:
        """测试项在所属分组页里的行号；找不到返回 -1。"""
        return self._row_of_in(self.item_tables.get(self._group_of(item_id)),
                               item_id)

    def _current_table(self) -> Optional[QTableWidget]:
        widget = self.item_tabs.currentWidget()
        return widget if isinstance(widget, QTableWidget) else None

    def _current_group(self) -> str:
        table = self._current_table()
        for group, candidate in self.item_tables.items():
            if candidate is table:
                return group
        return ""

    def _selected_id(self) -> str:
        table = self._current_table()
        if table is None:
            return ""
        row = table.currentRow()
        item = table.item(row, COL_TITLE) if row >= 0 else None
        return str(item.data(Qt.UserRole)) if item is not None else ""

    def _move_selected(self, delta: int) -> None:
        if self._busy:
            return
        item_id = self._selected_id()
        if not item_id or item_id not in self.order or self._is_fixed(item_id):
            return
        group = self._group_of(item_id)
        index = self.order.index(item_id)
        target = index + delta
        if target < 0 or target >= len(self.order):
            return
        # 只在本分组内上下移动；跨目录换组请直接改脚本所在目录。
        if (self._group_of(self.order[target]) != group
                or self._is_fixed(self.order[target])):
            return
        self.order[index], self.order[target] = (self.order[target],
                                                 self.order[index])
        self._render_table()

    def _open_selected_script(self) -> None:
        item_id = self._selected_id()
        spec = self.specs.get(item_id)
        if not spec:
            return
        path = Path(str(spec.get("path") or ""))
        if path.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _open_run_dir(self) -> None:
        target = self.run_dir if self.run_dir is not None else self.cfg.logs_dir
        Path(target).mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _open_history(self) -> None:
        from .history_dialog import HistoryDialog

        HistoryDialog(self.cfg, self).exec_()

    # ── 开始 / 停止 ─────────────────────────────────────────────────────────
    def _start_ids(self) -> List[str]:
        """只取当前 Tab 页里勾选的测试项。"""
        group = self._current_group()
        if not group:
            return []
        return [item_id for item_id in self.order
                if item_id in self.checked
                and not self._is_fixed(item_id)
                and self._group_of(item_id) == group]

    # ── 运行参数：运动速度 / 末端负载 ───────────────────────────────────────
    def _load_run_settings_ui(self) -> None:
        """配置默认值（+ 上次界面保存值）填进控件。

        调用点在 `_build_ui` 中段，此时日志控件还没建好——这里不写日志。
        """
        try:
            base = read_hardware(hardware_config_path(Path(self.cfg.root)))
        except Exception:                        # noqa: BLE001
            base = {}
        try:
            crit = read_criteria(criteria_config_path(Path(self.cfg.root)))
        except Exception:                        # noqa: BLE001
            crit = {}
        arm = base.get("arm") if isinstance(base.get("arm"), dict) else {}
        ee = base.get("end_effector") if isinstance(base.get("end_effector"), dict) else {}
        repeat = crit.get("arm.repeat") if isinstance(crit.get("arm.repeat"), dict) else {}
        speed = arm.get("speed", 0.2)
        trajectory_speed = arm.get("trajectory_speed",
                                   TRAJECTORY_SPEED_DEFAULT)
        repeat_hold_s = repeat.get("hold_s", HOLD_DEFAULT)
        mass = ee.get("mass_kg")
        com = ee.get("com_m") or [0.0, 0.0, 0.0]
        enabled = mass is not None
        # 每次都从配置文件起算：不读上一次界面留下的值，重启后没有历史遗留。

        try:
            self.speed_spin.setValue(float(speed))
        except (TypeError, ValueError):
            self.speed_spin.setValue(0.2)
        try:
            self.trajectory_speed_spin.setValue(float(trajectory_speed))
        except (TypeError, ValueError):
            self.trajectory_speed_spin.setValue(TRAJECTORY_SPEED_DEFAULT)
        try:
            self.hold_spin.setValue(float(repeat_hold_s))
        except (TypeError, ValueError):
            self.hold_spin.setValue(HOLD_DEFAULT)
        self.payload_check.setChecked(enabled)
        try:
            self.mass_spin.setValue(float(mass if mass is not None else 0.0))
        except (TypeError, ValueError):
            self.mass_spin.setValue(0.0)
        for spin, value in zip(self.com_spins, list(com) + [0.0, 0.0, 0.0]):
            try:
                spin.setValue(float(value))
            except (TypeError, ValueError):
                spin.setValue(0.0)
        self._on_payload_toggled()

        # 有 dxl 段的台架才用蓝牙默认地址：没有该段的旧配置/假 SDK 环境
        # 保持为空，方向项继续走编码器/IMU 判据。
        dxl = base.get("dxl")
        self._bt_channel = 1
        if isinstance(dxl, dict):
            bt_mac = (str(dxl.get("bluetooth") or "").strip().upper()
                      or DEFAULT_DXL_BLUETOOTH)
            try:
                self._bt_channel = int(dxl.get("channel") or 1)
            except (TypeError, ValueError):
                self._bt_channel = 1
        else:
            bt_mac = ""
        self.bt_combo.clear()
        self.bt_combo.addItem(bt_mac)
        self.bt_combo.setCurrentText(bt_mac)
        supported, why = bt.rfcomm_capability()
        self._set_bt_status("ok" if supported else "error", why)

    def _on_payload_toggled(self, *_args) -> None:
        on = bool(self.payload_check.isChecked())
        for widget in (self.mass_spin, *self.com_spins):
            widget.setEnabled(on)

    # ── DXL360S 蓝牙：管理 + 状态 ───────────────────────────────────────────
    def _set_bt_status(self, level: str, text: str) -> None:
        color = {"ok": "#1a7f37", "warn": "#b26a00",
                 "error": "#c0392b", "info": "#666666"}.get(str(level), "#666666")
        if hasattr(self, "bt_status"):
            self.bt_status.setStyleSheet(f"color:{color};")
            self.bt_status.setText(str(text))

    @staticmethod
    def _with_wait_cursor(func):
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            return func()
        finally:
            QApplication.restoreOverrideCursor()

    def _refresh_bluetooth_devices(self) -> None:
        """读已配对设备（bluetoothctl，最多几秒）。按钮触发，同步执行。"""
        self._set_bt_status("info", "正在读取已配对设备…")
        QApplication.processEvents()
        devices, detail = self._with_wait_cursor(bt.list_paired_devices)
        adapter = self._with_wait_cursor(bt.adapter_status)

        current = self.bt_combo.currentText().strip()
        self.bt_combo.blockSignals(True)
        self.bt_combo.clear()
        for device in devices:
            self.bt_combo.addItem(str(device.get("mac") or ""))
            name = str(device.get("name") or "")
            if name:
                self.bt_combo.setItemData(self.bt_combo.count() - 1, name,
                                          Qt.ToolTipRole)
        if current:
            index = self.bt_combo.findText(current)
            if index >= 0:
                self.bt_combo.setCurrentIndex(index)
            else:
                self.bt_combo.setEditText(current)
        elif devices:
            self.bt_combo.setCurrentIndex(0)
        else:
            self.bt_combo.setEditText("")
        self.bt_combo.blockSignals(False)

        parts = []
        powered = adapter.get("powered")
        if powered is True:
            parts.append("适配器已上电")
        elif powered is False:
            parts.append("适配器未上电")
        if devices:
            parts.append(f"已配对 {len(devices)} 台")
        if detail:
            parts.append(str(detail))
        level = "ok" if (powered is True or devices) else "warn"
        self._set_bt_status(level, "；".join(parts) or "未读到蓝牙设备")

    def _probe_bluetooth(self) -> None:
        try:
            mac = bt.normalize_mac(self.bt_combo.currentText())
        except bt.BluetoothError as exc:
            self._set_bt_status("error", str(exc))
            return
        if not mac:
            self._set_bt_status("warn", "未填写蓝牙地址（留空 = 不用蓝牙）")
            return
        self._set_bt_status("info", f"正在连接 {mac}…")
        QApplication.processEvents()
        result = self._with_wait_cursor(
            lambda: bt.probe(mac,
                             channel=int(getattr(self, "_bt_channel", 1))))
        self._set_bt_status(str(result.get("level") or "error"),
                            str(result.get("text") or ""))

    def _collect_run_settings(self) -> dict:
        return {
            "speed": float(self.speed_spin.value()),
            "trajectory_speed": float(self.trajectory_speed_spin.value()),
            "repeat_hold_s": float(self.hold_spin.value()),
            "payload_enabled": bool(self.payload_check.isChecked()),
            "mass": float(self.mass_spin.value()),
            "com": [float(spin.value()) for spin in self.com_spins],
            "dxl_bluetooth": self.bt_combo.currentText().strip(),
        }

    def _confirm_start(self, group: str, ids: List[str]) -> bool:
        """开始测试前统一提醒一次环境；各测试项不再逐项弹这个确认。"""
        if not getattr(self, "ask_start_confirmation", True):
            return True
        if os.environ.get("NEXFORM_BENCH_AUTO_CONFIRM", "").strip().lower() in (
                "1", "true", "yes", "on"):
            return True
        lines = []
        for item_id in ids[:8]:
            title = str(self.specs.get(item_id, {}).get("title") or item_id)
            lines.append(f"· {title}（{item_id}）")
        if len(ids) > 8:
            lines.append(f"… 共 {len(ids)} 项")
        text = (
            f"即将运行「{group or '—'}」页的 {len(ids)} 个测试项：\n\n"
            + "\n".join(lines)
            + "\n\n请确认：活动范围内无人、无障碍；机械臂已固定；"
              "物理急停在手。\n是否开始？")
        answer = QMessageBox.question(
            self, "开始测试", text,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        return answer == QMessageBox.Yes

    def _on_start(self) -> None:
        if (self._busy or self._maintenance_running or self._closing
                or self._starting or self._zero_g_running):
            return
        # 先置灰再弹确认：确认框打开期间按钮也不可再点。
        self._starting = True
        self._apply_button_state()
        try:
            group = self._current_group()
            ids = self._start_ids()
            if not ids:
                QMessageBox.information(
                    self, "没有选中测试项",
                    f"当前分组「{group or '—'}」里没有勾选的测试项。")
                return
            serial = self.serial_edit.text().strip()
            if not serial:
                QMessageBox.warning(
                    self, "缺少机械臂编号",
                    "请先扫码或手工输入机械臂编号，再开始测试。")
                self.serial_edit.setFocus()
                return
            self.run_serial = serial
            self.serial_edit.setText(serial)
            self._append_log("info", "框架", f"机械臂编号：{serial}")
            if not self._confirm_start(group, ids):
                self._append_log("warn", "框架", "操作员取消开始测试。")
                return
            self._set_busy(True)
            self._append_log("info", "框架",
                             f"起始分组：{group}（{len(ids)} 项）")
            self._start_run(ids)
        finally:
            self._starting = False
            self._apply_button_state()

    def _start_run(self, ids: List[str]) -> None:
        started_at = store.now_iso()
        run_id = store.new_run_id()
        run_dir = store.run_dir(self.cfg, run_id, started_at)
        try:
            run_dir.mkdir(parents=True, exist_ok=True)
            console = open(run_dir / "console.log", "a", encoding="utf-8")
        except OSError as exc:
            self._append_log("error", "框架", f"无法创建运行日志：{exc}")
            self._set_busy(False)
            return

        # 界面参数 → 运行专用 hardware.yaml / criteria.yaml（不动随包配置）。
        # 写不出来就不开跑：速度/负载/停稳是安全相关参数，不能静默用旧值。
        settings = self._collect_run_settings()
        try:
            hw_path = write_runtime_hardware(
                hardware_config_path(Path(self.cfg.root)),
                run_dir / "hardware.yaml", settings)
            criteria_path = write_runtime_criteria(
                criteria_config_path(Path(self.cfg.root)),
                run_dir / "criteria.yaml", settings)
        except Exception as exc:                 # noqa: BLE001
            self._append_log("error", "框架", f"生成运行参数失败：{exc}")
            console.close()
            self._set_busy(False)
            return

        self.run_id = run_id
        self.client_log_id = store.new_client_log_id()
        self.run_dir = run_dir
        self.expected_ids = list(ids)
        self.outcome = None
        self._run_end_seen = False
        self._run_done = False
        self.status = {}
        for item_id in ids:
            self.status[item_id] = ("pending", "")
        for spec in LIFECYCLE_SPECS:
            if spec["id"] in self.specs:
                self.status[spec["id"]] = ("auto", "")
        self._render_table()
        self.progress.setMaximum(len(ids))
        self.progress.setValue(0)
        self.progress.setFormat("%v / %m")
        self.lbl_run.setText(f"本次运行：{run_dir.parent.name} / {run_id}")
        self.lbl_run.setToolTip(str(run_dir))
        if settings["payload_enabled"]:
            payload = (f"{settings['mass']:.3f} kg，质心 "
                       + " ".join(f"{v:+.3f}" for v in settings["com"]) + " m")
        else:
            payload = "不写入（保持固件当前 payload）"
        self._append_log("info", "框架",
                         f"运行参数：运动速度 {settings['speed']:.2f}×；"
                         f"轨迹回放 {settings['trajectory_speed']:.2f}×；"
                         f"重复定位停稳 {settings['repeat_hold_s']:.1f} s；"
                         f"DXL 蓝牙 {settings.get('dxl_bluetooth') or '不用'}；"
                         f"末端负载 {payload}；配置 {hw_path.name}"
                         f" / {criteria_path.name}")

        self.console = console
        self._console_write(
            f"# NexForm Bench 运行 {run_id}\n"
            f"# 上传 ID {self.client_log_id}\n"
            f"# 日期 {started_at}  台架 {self.cfg.host_id}  "
            f"机械臂 {self.run_serial}  操作员 {self.session.username}\n"
            f"# 测试项 {', '.join(ids)}\n")

        self.log_view.clear()
        self.raw_view.clear()
        self.tabs.setTabText(0, "运行日志")
        self._set_fault_tab_text("故障")
        self._fault_axes = ()
        self._fault_notified = False
        self.fault_page.start_run()
        self._append_log("info", "框架",
                         f"开始运行 {run_id}：{len(ids)} 项；日志 {run_dir}")

        runner = RunClient(self.cfg, self)
        self.run_client = runner
        runner.sig_event.connect(self._on_event)
        runner.sig_stderr.connect(self._on_stderr)
        runner.sig_finished.connect(self._on_process_finished)
        runner.sig_error.connect(self._on_runner_error)
        runner.start(run_id=run_id, item_ids=ids, log_dir=run_dir,
                     fake=bool(self.cfg.fake), hardware_config=hw_path,
                     criteria_file=criteria_path)

    def _on_runner_error(self, text: str) -> None:
        self._append_log("error", "运行器", str(text))
        if self.run_client is not None and not self.run_client.running():
            self._finish_run(-1, 0)

    def _on_process_finished(self, code: int, status: int) -> None:
        self._finish_run(int(code), int(status))

    def _finish_run(self, code: int, status: int) -> None:
        if self._run_done:
            return
        self._run_done = True
        self.fault_page.set_run_active(False)
        if self.console is not None:
            self._console_write(f"# 运行器退出：code={code} status={status}\n")
        if not self._run_end_seen:
            self._append_log("warn", "框架",
                             "运行器未正常结束，按「中止」记录。")
            outcome = {
                "ok": False, "aborted": True, "items": [],
                "abort_reason": "运行器未正常结束",
                "started_at": "", "ended_at": store.now_iso(),
                "duration_s": 0.0,
            }
        else:
            outcome = self.outcome or {}
        self._apply_lifecycle_status(outcome)
        self._finalize(outcome)
        self.run_client = None
        self._set_busy(False)
        self._focus_serial()

    def _on_stop(self) -> None:
        if not self._busy or self.run_client is None:
            return
        self._append_log("warn", "框架", "已请求停止，等待测试项放手…")
        self.run_client.stop()

    # ── 手工零重力 ──────────────────────────────────────────────────────────
    def _on_zero_g_toggle(self) -> None:
        if self._zero_g_running:
            self._request_zero_g_stop()
            return
        if (self._busy or self._maintenance_running or self._lifecycle_running
                or self._closing or self._starting
                or bool(getattr(self.cfg, "fake", False))):
            return
        if (self._zero_g_worker is not None
                and self._zero_g_worker.isRunning()):
            return
        if self.ask_start_confirmation:
            answer = QMessageBox.question(
                self, "进入零重力",
                "进入零重力后机械臂会变轻、可由人手拖动。\n"
                "请先托稳末端，并确认活动范围内无人、无障碍。\n\n是否进入？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return
        self._zero_g_running = True
        self._zero_g_stopping = False
        self._apply_button_state()
        self._append_log("info", "零重力", "正在连接机械臂并进入零重力…")
        worker = ZeroGWorker(self)
        worker.sig_started.connect(self._on_zero_g_started)
        worker.sig_stopped.connect(self._on_zero_g_stopped)
        worker.sig_failed.connect(self._on_zero_g_failed)
        worker.finished.connect(self._on_zero_g_finished)
        worker.finished.connect(worker.deleteLater)
        self._zero_g_worker = worker
        worker.start()

    def _request_zero_g_stop(self) -> None:
        worker = self._zero_g_worker
        if worker is None:
            return
        self._zero_g_stopping = True
        self.btn_zero_g.setEnabled(False)
        self._append_log("info", "零重力", "正在退出零重力…")
        worker.request_stop()

    def _on_zero_g_started(self, port: str) -> None:
        self._zero_g_active = True
        self._zero_g_running = True
        self._zero_g_stopping = False
        self.btn_zero_g.setText("退出零重力")
        self.btn_zero_g.setStyleSheet(
            "background:#a15c00;color:white;font-weight:bold;")
        self._append_log("ok", "零重力",
                         f"已进入零重力（{port}），可拖动末端")
        self._apply_button_state()

    def _on_zero_g_stopped(self, reason: str) -> None:
        self._zero_g_active = False
        self._zero_g_running = False
        self._zero_g_stopping = False
        self.btn_zero_g.setText("进入零重力")
        self.btn_zero_g.setStyleSheet("")
        self._append_log("info", "零重力",
                         f"已退出零重力（{reason}），机械臂保持当前位置")
        self._apply_button_state()

    def _on_zero_g_failed(self, text: str) -> None:
        self._zero_g_active = False
        self._zero_g_running = False
        self._zero_g_stopping = False
        self.btn_zero_g.setText("进入零重力")
        self.btn_zero_g.setStyleSheet("")
        self._append_log("error", "零重力", str(text))
        self._apply_button_state()

    def _on_zero_g_finished(self) -> None:
        self._zero_g_worker = None

    def _on_estop(self) -> None:
        if self._zero_g_running and self._zero_g_worker is not None:
            self._append_log("error", "零重力", "急停：已发送 emergency_stop")
            self._zero_g_worker.estop()
            return
        if self.run_client is not None and self.run_client.running():
            self._append_log("error", "框架", "已发送急停")
            self.run_client.estop()
        else:
            self._append_log("info", "框架", "急停：当前没有运行中的测试。")

    def _set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        self._apply_button_state()

    def _apply_button_state(self) -> None:
        """测试运行中 / 维护动作中 / fake 模式：维护按钮变灰。

        fake 模式只是**不接触硬件**：执行框架本身必须可用，否则 `--fake`
        演示/离线验证连测试都开不了。所以「开始/刷新/排序」与「维护」分开判。
        """
        ui_idle = (not self._busy and not self._maintenance_running
                   and not self._lifecycle_running
                   and not self._closing and not self._starting
                   and not self._zero_g_running)
        hw_idle = ui_idle and not bool(getattr(self.cfg, "fake", False))
        for widget in (self.btn_start, self.btn_refresh, self.btn_all,
                       self.btn_none, self.btn_up, self.btn_down,
                       self.serial_edit, self.speed_spin,
                       self.trajectory_speed_spin, self.hold_spin,
                       self.payload_check):
            widget.setEnabled(ui_idle)
        for widget in (self.bt_combo, self.btn_bt_refresh, self.btn_bt_probe):
            widget.setEnabled(ui_idle)
        # 质量/质心还受「写入末端负载」勾选控制。
        for widget in (self.mass_spin, *self.com_spins):
            widget.setEnabled(ui_idle and self.payload_check.isChecked())
        for widget in (self.btn_clear_faults, self.btn_reset_faults,
                       self.btn_activate, self.btn_erase):
            widget.setEnabled(hw_idle)
        # 零重力是长驻会话：活动期间只保留「退出」入口（急停不受此门控）。
        self.btn_zero_g.setEnabled(
            hw_idle or (self._zero_g_running and not self._zero_g_stopping))
        self.fault_page.set_controls(can_maintain=hw_idle,
                                     can_snapshot=hw_idle)
        self.btn_stop.setEnabled(self._busy)
        self.item_tabs.setEnabled(not (self._busy or self._lifecycle_running))
        if bool(getattr(self.cfg, "fake", False)):
            self.btn_clear_faults.setToolTip("fake 模式不接触硬件，维护按钮不可用")
            self.btn_reset_faults.setToolTip("fake 模式不接触硬件，维护按钮不可用")
            self.btn_activate.setToolTip("fake 模式不接触硬件，不能激活")
            self.btn_erase.setToolTip("fake 模式不接触硬件，不能擦除")
        else:
            self.btn_clear_faults.setToolTip(
                "连接 STM32 执行 clear_faults（测试运行中不可用）")
            self.btn_reset_faults.setToolTip(
                "连接 STM32 执行 reset，清除急停锁存（不会自动使能；测试运行中不可用）")
            self.btn_activate.setToolTip(
                "手动连接 STM32 读取授权；未激活时领取凭据并写入（0x3F）")
            self.btn_erase.setToolTip(
                "失能后进 DFU 擦除授权扇区 6；擦除后必须重新激活才能再使能")

    # ── 维护动作：清除错误 / 复位 ───────────────────────────────────────────
    def _on_maintenance(self, action: str) -> None:
        if not (not self._busy and not self._maintenance_running
                and not self._closing and not self._zero_g_running
                and not bool(getattr(self.cfg, "fake", False))):
            return
        self._maintenance_running = True
        self._apply_button_state()
        label = ACTIONS.get(action, action)
        self._append_log("info", "维护", f"{label}：连接 STM32 …")
        worker = MaintenanceWorker(action, self)
        worker.sig_done.connect(self._on_maintenance_done)
        worker.sig_state.connect(self._handle_arm_state)
        worker.finished.connect(worker.deleteLater)
        self._maint_worker = worker
        worker.start()

    def _on_maintenance_done(self, ok: bool, text: str) -> None:
        self._append_log("ok" if ok else "error", "维护", str(text))
        self._maintenance_running = False
        self._maint_worker = None
        self._apply_button_state()

    # ── 手动激活 / 擦除 ─────────────────────────────────────────────────────
    def _on_lifecycle(self, which: str) -> None:
        if (self._busy or self._maintenance_running or self._lifecycle_running
                or self._closing or self._starting or self._zero_g_running
                or bool(getattr(self.cfg, "fake", False))):
            return
        from ..lifecycle import build_hooks

        pre, post = build_hooks()
        hook = pre if which == "activate" else post
        if hook is None:
            QMessageBox.warning(
                self, "未配置",
                "运行前后置未启用（config/hardware.yaml 的 lifecycle，"
                "或 NEXFORM_BENCH_SKIP_LIFECYCLE 已设置）。")
            return
        item_id = (LIFECYCLE_ACTIVATE if which == "activate"
                   else LIFECYCLE_ERASE)
        if which == "activate":
            title = "激活授权"
            text = ("将连接 STM32 读取授权；未激活时领取凭据并写入"
                    "（云端会提交 production.yaml 里的联系人信息）。\n确认继续？")
        else:
            title = "擦除授权"
            text = ("将先失能整臂（可能下垂），然后进 DFU 擦除授权扇区 6。\n"
                    "擦除后设备回到未激活，必须重新激活才能再使能。确认继续？")
        answer = QMessageBox.question(
            self, title, text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            self._append_log("info", item_id, "操作员取消。")
            return
        self._lifecycle_running = True
        self._set_status(item_id, "running",
                         "手动激活中…" if which == "activate" else "手动擦除中…")
        self._append_log("info", item_id, f"手动{title}：开始")
        self._apply_button_state()
        worker = LifecycleWorker(which, self)
        self._lifecycle_worker = worker
        worker.sig_line.connect(
            lambda level, text, i=item_id: self._append_log(level, i, text))
        worker.sig_done.connect(self._on_lifecycle_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_lifecycle_done(self, which: str, ok: bool, detail: str) -> None:
        item_id = (LIFECYCLE_ACTIVATE if which == "activate"
                   else LIFECYCLE_ERASE)
        self._lifecycle_running = False
        self._lifecycle_worker = None
        self._set_status(item_id, "pass" if ok else "fail", detail)
        self._append_log(
            "ok" if ok else "error", item_id,
            f"结束：{STATUS_TEXT['pass' if ok else 'fail']}"
            + (f"｜{detail}" if detail else ""))
        self._apply_button_state()

    def _on_snapshot(self) -> None:
        """空闲时只读状态：连一次 STM32，读状态，断开。"""
        if not (not self._busy and not self._maintenance_running
                and not self._closing and not self._zero_g_running
                and not bool(getattr(self.cfg, "fake", False))):
            return
        self._maintenance_running = True
        self.fault_page.set_snapshot_running(True)
        self._apply_button_state()
        self._append_log("info", "故障", "读取机械臂状态（只读，不使能）…")
        worker = SnapshotWorker(self)
        worker.sig_done.connect(self._on_snapshot_done)
        worker.finished.connect(worker.deleteLater)
        self._snapshot_worker = worker
        worker.start()

    def _on_snapshot_done(self, ok: bool, text: str, payload: dict) -> None:
        self._maintenance_running = False
        self._snapshot_worker = None
        self.fault_page.set_snapshot_running(False)
        if payload:
            self._handle_arm_state(payload)
        self._append_log("ok" if ok else "error", "故障", str(text))
        self._apply_button_state()

    # ── 事件 ────────────────────────────────────────────────────────────────
    def _on_event(self, event: dict) -> None:
        kind = str(event.get("t") or "")
        item_id = str(event.get("item") or "")
        if kind == "run_start":
            self._append_log("info", "框架",
                             f"运行开始，共 {len(event.get('items') or [])} 项")
        elif kind == "item_start":
            self._set_status(item_id, "running")
            self._append_log(
                "info", item_id,
                f"开始：{event.get('title') or item_id}"
                f"（{Path(str(event.get('script') or '')).name}）")
        elif kind == "log":
            self._append_log(str(event.get("level") or "info"),
                             item_id or "框架", str(event.get("text") or ""),
                             ts=str(event.get("ts") or ""))
        elif kind == "progress":
            text = str(event.get("text") or "")
            if text:
                self._append_log("info", item_id,
                                 f"{text}（{float(event.get('frac') or 0) * 100:.0f}%）")
        elif kind == "arm_state":
            self._handle_arm_state(event)
        elif kind == "direction_model":
            self._handle_direction_model(event)
        elif kind == "ask":
            self._handle_ask(event)
        elif kind == "item_end":
            if self._model_window is not None and item_id == self._model_item:
                self._close_model_window()
            status = str(event.get("status") or "fail")
            detail = str(event.get("detail") or "")
            self._set_status(item_id, status, detail)
            self.progress.setValue(self.progress.value() + 1)
            self._append_log(
                "ok" if status == "pass" else
                ("warn" if status in ("skip", "aborted") else "error"),
                item_id,
                f"结束：{STATUS_TEXT.get(status, status)}"
                + (f"｜{detail}" if detail else "")
                + f"（{event.get('duration_s')}s）")
        elif kind == "run_pre_start":
            self._set_status(LIFECYCLE_ACTIVATE, "running", "正在激活…")
        elif kind == "run_pre_end":
            self._lifecycle_end(LIFECYCLE_ACTIVATE, event)
        elif kind == "run_post_start":
            self._set_status(LIFECYCLE_ERASE, "running", "正在擦除…")
        elif kind == "run_post_end":
            self._lifecycle_end(LIFECYCLE_ERASE, event)
        elif kind == "run_end":
            self._close_model_window()
            self._run_end_seen = True
            self.outcome = dict(event)
            self._apply_lifecycle_status(self.outcome)
        elif kind == "fatal":
            self._append_log("error", "运行器", str(event.get("message") or "致命错误"))
            if str(event.get("traceback") or ""):
                self._append_log("error", "运行器", str(event["traceback"]))

    def _lifecycle_end(self, item_id: str, event: dict) -> None:
        ok = bool(event.get("ok"))
        detail = str(event.get("detail") or "")
        status = "pass" if ok else "fail"
        self._set_status(item_id, status, detail)
        self._append_log(
            "ok" if ok else "error", item_id,
            f"结束：{STATUS_TEXT.get(status, status)}"
            + (f"｜{detail}" if detail else ""))

    def _apply_lifecycle_status(self, outcome: dict) -> None:
        """把 run_end 里的 pre/post 结果同步到两条固定行。"""
        outcome = outcome or {}
        pre = outcome.get("pre")
        for key, item_id in (("pre", LIFECYCLE_ACTIVATE),
                             ("post", LIFECYCLE_ERASE)):
            if item_id not in self.specs:
                continue
            data = outcome.get(key)
            if not isinstance(data, dict):
                if key == "post" and isinstance(pre, dict) and not pre.get("ok"):
                    detail = "跳过（前置激活失败）"
                else:
                    detail = "跳过（未启用或假运行）"
                self._set_status(item_id, "skip", detail)
            else:
                self._set_status(
                    item_id, "pass" if data.get("ok") else "fail",
                    str(data.get("detail") or ""))

    def _set_fault_tab_text(self, text: str) -> None:
        index = self.tabs.indexOf(self.fault_page)
        if index >= 0:
            self.tabs.setTabText(index, str(text))

    def _focus_fault_page(self) -> None:
        """故障出现时翻到故障页，并把底部面板拉高到 7 轴一屏可见。"""
        self.tabs.setCurrentWidget(self.fault_page)
        total = self.split.height()
        if total > 0:
            bottom = max(460, total // 2)
            self.split.setSizes([max(160, total - bottom), bottom])

    def _handle_arm_state(self, event: dict) -> None:
        """运行中的状态/故障快照：更新故障页，故障出现时自动翻到该页。"""
        self.fault_page.update_event(event)
        if not bool(event.get("online", True)):
            return
        axes = tuple(int(x) for x in (event.get("fault_axes") or []))
        global_fault = (int(event.get("mode") or 0) == 6
                        or bool(int(event.get("flags") or 0) & 1))
        faulted = bool(axes) or global_fault
        self._fault_axes = axes
        if faulted and not self._fault_notified:
            self._fault_notified = True
            self._set_fault_tab_text("故障 ●")
            self._focus_fault_page()
            self._append_log("warn", "故障", self.fault_page.head.text())
        elif not faulted and self._fault_notified:
            self._fault_notified = False
            self._set_fault_tab_text("故障")

    def _handle_direction_model(self, event: dict) -> None:
        """方向检查的单弹窗：实时刷新模型位姿，停稳后由 ask 启用判定按钮。"""
        action = str(event.get("action") or "update")
        if action == "close":
            self._close_model_window()
            return
        path = str(event.get("image") or "")
        text = str(event.get("text") or "")
        if not path:
            return
        if self._model_window is None:
            self._model_window = DirectionDialog(
                self, on_answer=self._send_ask_answer)
            self._model_item = str(event.get("item") or "")
        if event.get("choices"):
            self._model_window.set_choices(
                [str(x) for x in event.get("choices") or []],
                event.get("default"))
        self._model_window.update_pose(path, text)
        self._model_window.show()
        self._model_window.raise_()

    def _send_ask_answer(self, ask_id: str, value) -> None:
        if self.run_client is not None:
            self.run_client.send({"t": "answer", "ask_id": ask_id,
                                  "value": value})

    def _close_model_window(self) -> None:
        if self._model_window is not None:
            self._model_window.close()
            self._model_window.deleteLater()
            self._model_window = None
        self._model_item = ""

    def _handle_ask(self, event: dict) -> None:
        question = str(event.get("question") or "请确认")
        choices = [str(x) for x in (event.get("choices") or [])]
        default = event.get("default")
        ask_id = str(event.get("ask_id") or "")
        item_id = str(event.get("item") or "")
        image = str(event.get("image") or "")
        if (image and self._model_window is not None
                and item_id == self._model_item
                and str(event.get("kind") or "") != "number"):
            # 方向检查：复用同一个弹窗，启用判定按钮（不另开确认框）
            self._model_window.present_ask(
                ask_id, question, choices, default)
            self._model_window.show()
            self._model_window.raise_()
            return
        if image and str(event.get("kind") or "") != "number":
            value = self._ask_with_image(
                item_id, question, choices, default, image)
            if self.run_client is not None:
                self.run_client.send({"t": "answer", "ask_id": ask_id,
                                      "value": value})
            return
        if str(event.get("kind") or "") == "number":
            value, ok = QInputDialog.getDouble(
                self, f"{item_id}｜数值输入", question,
                0.0 if default is None else float(default),
                float(event.get("minimum") if event.get("minimum") is not None
                      else -1e9),
                float(event.get("maximum") if event.get("maximum") is not None
                      else 1e9),
                int(event.get("decimals") if event.get("decimals") is not None
                    else 3))
            if self.run_client is not None:
                self.run_client.send({"t": "answer", "ask_id": ask_id,
                                      "value": value if ok else None})
            return
        box = QMessageBox(self)
        box.setWindowTitle(f"{item_id}｜人工确认")
        box.setText(question)
        box.setIcon(QMessageBox.Question)
        buttons = []
        if choices:
            for choice in choices:
                buttons.append((box.addButton(choice, QMessageBox.AcceptRole),
                                choice))
        else:
            buttons.append((box.addButton("是", QMessageBox.YesRole), True))
            buttons.append((box.addButton("否", QMessageBox.NoRole), False))
        for button, value in buttons:
            if value == default:
                box.setDefaultButton(button)
        box.exec_()
        clicked = box.clickedButton()
        value = default
        for button, candidate in buttons:
            if clicked is button:
                value = candidate
                break
        if self.run_client is not None:
            self.run_client.send({"t": "answer", "ask_id": ask_id, "value": value})

    def _ask_with_image(self, item_id: str, question: str, choices: List[str],
                        default, image_path: str):
        """带图片（URDF 模型图）的人工确认框。关闭窗口返回默认选项。"""
        dlg = QDialog(self)
        dlg.setWindowTitle(f"{item_id}｜人工确认")
        dlg.setMinimumWidth(580)
        lay = QVBoxLayout(dlg)
        text = QLabel(question)
        text.setWordWrap(True)
        lay.addWidget(text)
        pix = QPixmap(image_path)
        if pix.isNull():
            hint = QLabel(f"（模型图无法加载：{image_path}）")
            hint.setStyleSheet("color:#b26a00;")
            lay.addWidget(hint)
        else:
            if pix.width() > 560 or pix.height() > 420:
                pix = pix.scaled(560, 420, Qt.KeepAspectRatio,
                                 Qt.SmoothTransformation)
            img = QLabel()
            img.setAlignment(Qt.AlignCenter)
            img.setPixmap(pix)
            lay.addWidget(img)
        row = QHBoxLayout()
        row.addStretch(1)
        result = {"value": default}

        def pick(dialog, value):
            result["value"] = value
            dialog.accept()

        buttons = []
        if choices:
            for choice in choices:
                btn = QPushButton(choice)
                btn.clicked.connect(
                    lambda _checked=False, c=choice: pick(dlg, c))
                buttons.append((btn, choice))
        else:
            for label, val in (("是", True), ("否", False)):
                btn = QPushButton(label)
                btn.clicked.connect(
                    lambda _checked=False, v=val: pick(dlg, v))
                buttons.append((btn, val))
        for btn, value in buttons:
            row.addWidget(btn)
            if value == default:
                btn.setDefault(True)
                btn.setFocus()
        lay.addLayout(row)
        dlg.exec_()
        return result["value"]

    def _on_stderr(self, text: str) -> None:
        self._console_write(text)
        cursor = self.raw_view.textCursor()
        cursor.movePosition(QTextCursor.End)
        self.raw_view.setTextCursor(cursor)
        self.raw_view.insertPlainText(str(text))
        self.raw_view.verticalScrollBar().setValue(
            self.raw_view.verticalScrollBar().maximum())

    # ── 收尾：本地记录 + 上传 ───────────────────────────────────────────────
    def _finalize(self, outcome: dict) -> None:
        if self.outcome is None:
            self.outcome = dict(outcome)
        outcome = self.outcome or {}
        if self.console is not None:
            try:
                self.console.close()
            except OSError:
                pass
            self.console = None
        if self.run_dir is None or not self.run_id:
            return

        if not self.client_log_id:
            self.client_log_id = store.new_client_log_id()
        record = store.build_record(
            run_id=self.run_id, session=self.session, cfg=self.cfg,
            outcome=outcome,
            client_log_id=self.client_log_id,
            started_at=str(outcome.get("started_at") or ""),
            ended_at=str(outcome.get("ended_at") or ""),
            device_serial=str(self.run_serial or ""),
            console_path=str(self.run_dir / "console.log"),
        )
        record["run_dir"] = str(self.run_dir)
        # 会话与上传共用配置里的同一个 testItem（服务端逐字比对）。
        record["test_item"] = str(self.cfg.server_test_item or "")
        store.atomic_json(self.run_dir / "run.json", record)
        store.append_index(self.cfg, store.index_entry(record))

        result_text = {"pass": "通过", "fail": "失败", "aborted": "中止"}.get(
            record["result"], record["result"])
        self._append_log(
            "ok" if record["overall_ok"] else "error", "框架",
            f"运行结束：{result_text}；记录 {self.run_dir / 'run.json'}")

        self._enqueue_upload(record)
        self._refresh_queue()

    def _enqueue_upload(self, record: dict) -> None:
        if self.uploader is None or self.outbox is None:
            self._append_log("warn", "上传", "未启用上传队列。")
            return
        events_path = self.run_dir / "events.jsonl"
        if not events_path.is_file():
            self._append_log("warn", "上传", "没有 events.jsonl，跳过上传。")
            return
        try:
            gz, sha, gz_bytes, raw_bytes = store.gzip_file(events_path)
            metadata = build_metadata(
                cfg=self.cfg, session=self.session,
                client_log_id=self.client_log_id, record=record,
                test_item=record.get("test_item") or "",
                gz_sha256=sha, gz_bytes=gz_bytes, raw_bytes=raw_bytes)
            self.outbox.enqueue(
                client_log_id=self.client_log_id,
                metadata=metadata, gz_bytes=gz)
            files = enqueue_identify_files(
                self.outbox, cfg=self.cfg, session=self.session,
                record=record, run_dir=self.run_dir)
            if files:
                self._append_log(
                    "info", "上传",
                    f"辨识参数文件已单独入队：{len(files)} 个。")
            self.uploader.wake()
            self._append_log("info", "上传", "已加入上传队列。")
        except Exception as exc:                 # noqa: BLE001 —— 本地记录已落盘
            self._append_log("error", "上传",
                             f"入队失败（本地记录保留）：{exc}")

    # ── 上传队列 ────────────────────────────────────────────────────────────
    def _refresh_queue(self) -> None:
        if self.uploader is None:
            self.lbl_queue.setText("上传队列：未启用")
            return
        pending, failed = self.uploader.counts()
        self.lbl_queue.setText(f"上传队列：待上传 {pending}｜失败 {failed}")
        self.btn_requeue.setEnabled(failed > 0)

    def _retry_upload(self) -> None:
        if self.uploader is not None:
            self.uploader.wake()

    def _requeue_upload(self) -> None:
        if self.uploader is not None:
            self.uploader.requeue_failed()

    # ── 日志 ────────────────────────────────────────────────────────────────
    def _append_log(self, level: str, item: str, text: str,
                    ts: str = "") -> None:
        stamp = _short_time(ts) if ts else datetime.now().strftime("%H:%M:%S")
        prefix = f"[{stamp}] " + (f"[{item}] " if item else "")
        color = LOG_COLOR.get(str(level), LOG_COLOR["info"])
        body = escape(prefix + str(text)).replace("\n", "<br/>")
        self.log_view.appendHtml(f'<span style="color:{color};">{body}</span>')
        bar = self.log_view.verticalScrollBar()
        bar.setValue(bar.maximum())
        if str(level) in ("warn", "error"):
            self.tabs.setTabText(0, "运行日志 ●")

    def _console_write(self, text: str) -> None:
        if self.console is None:
            return
        try:
            self.console.write(str(text))
            self.console.flush()
        except (ValueError, OSError):
            pass

    # ── 关闭 ────────────────────────────────────────────────────────────────
    def closeEvent(self, event) -> None:
        if self._zero_g_worker is not None:
            # 零重力是长驻会话：先停保活/退出零重力，再关窗口。
            self._zero_g_worker.request_stop()
            if not self._zero_g_worker.wait(5000):
                QMessageBox.warning(
                    self, "零重力未退出",
                    "零重力模式尚未退出，请稍后再关闭窗口。")
                event.ignore()
                return
            self._zero_g_worker = None
            self._zero_g_running = False
            self._zero_g_active = False
        if self._lifecycle_running:
            QMessageBox.warning(
                self, "操作进行中",
                "激活/擦除尚未完成，请等待结束后再关闭窗口。")
            event.ignore()
            return
        if self._busy:
            answer = QMessageBox.question(
                self, "测试进行中",
                "当前测试尚未结束。关闭窗口会停止测试并释放设备，确定退出？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                event.ignore()
                return
        # 从这里开始真的退出：先停运行器，最后停上传线程。
        self._closing = True
        if self.run_client is not None and self.run_client.running():
            self.run_client.estop()
            if not self.run_client.wait(3000):
                self.run_client.terminate()
                if not self.run_client.wait(1500):
                    self.run_client.kill()
                    self.run_client.wait(1000)
        if self.uploader is not None:
            self.uploader.request_stop()
            self.uploader.wait(3000)
        if self._maint_worker is not None and self._maint_worker.isRunning():
            self._maint_worker.wait(3000)
        if self._snapshot_worker is not None and self._snapshot_worker.isRunning():
            self._snapshot_worker.wait(3000)
        if self.console is not None:
            try:
                self.console.close()
            except OSError:
                pass
            self.console = None
        event.accept()


def _short_time(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%H:%M:%S")
    except (TypeError, ValueError):
        return time.strftime("%H:%M:%S")
