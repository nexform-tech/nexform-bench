# -*- coding: utf-8 -*-
"""测试项共用的硬件会话。

硬件层只用三套 SDK：

- 机械臂：`litearm-python`（`import litearm`，STM32 USB CDC）
- 夹爪：`litegrip-python`（`from litegrip import LiteGrip`）
- 灵巧手：`linkerbot` 的 `hand.l6` / `hand.o6`（绕开顶层 `__init__`，它会拖入 scipy）

配置在 `config/hardware.yaml`；SDK 装在环境里，或用 `sdk_paths` 指向源码目录。

安全约定：

- 会话打开时注册 `ctx.on_safety_stop`，关闭前注销；
- 除了收尾项，**不要**在正常返回路径上失能机械臂；
- 采集类会话 `enable=False`，绝不能让只读检查使能电机。
"""
from __future__ import annotations

import importlib
import os
import sys
import threading
import time
import types
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List

import yaml

try:
    from nexform_bench.paths import data_root
    ROOT = data_root()
except Exception:                      # noqa: BLE001 —— 离线单测不装包时退回源码布局
    ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "config" / "hardware.yaml"

_cache: Dict[str, Any] = {}


def config_path() -> Path:
    """硬件配置路径；`NEXFORM_BENCH_HW_CONFIG` 可覆盖（测试/多工位）。"""
    override = os.environ.get("NEXFORM_BENCH_HW_CONFIG", "")
    return Path(override).expanduser() if override else CONFIG_PATH


def load_config() -> dict:
    if "config" in _cache:
        return _cache["config"]
    data: dict = {}
    path = config_path()
    if path.is_file():
        with open(path, "r", encoding="utf-8") as fh:
            loaded = yaml.safe_load(fh) or {}
        if isinstance(loaded, dict):
            data = loaded
    _cache["config"] = data
    return data


def section(name: str) -> dict:
    value = load_config().get(name) or {}
    return value if isinstance(value, dict) else {}


def sdk_paths() -> List[Path]:
    """配置里存在（且真实是目录）的 SDK 源码目录。

    `NEXFORM_BENCH_SDK_PATHS` 里的目录**优先于**配置（联调/测试时钉 SDK）。
    """
    env = os.environ.get("NEXFORM_BENCH_SDK_PATHS", "")
    entries = [p for p in env.split(os.pathsep) if p.strip()]
    entries += list(load_config().get("sdk_paths") or [])
    out: List[Path] = []
    for entry in entries:
        path = Path(str(entry)).expanduser()
        if not path.is_absolute():
            path = ROOT / path
        if path.is_dir() and path not in out:
            out.append(path)
    return out


def ensure_sdk_paths() -> None:
    """把配置里的 SDK 源码目录加到 sys.path 最前面。

    环境变量 `NEXFORM_BENCH_SDK_PATHS` 用 `os.pathsep` 分隔，联调时不必改配置。
    """
    for path in reversed(sdk_paths()):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))


def verify_origin(module, label: str) -> Path:
    """导入后断言模块来自配置的 SDK 目录。

    本机有两份同名包时，裸 import 会落到错的那份（`litegrip` 实测发生过）。
    配了 `sdk_paths` 就必须验证 `__file__`，否则宁可直接失败。
    """
    file = Path(str(getattr(module, "__file__", "") or ""))
    roots = sdk_paths()
    if not roots:
        return file
    for root in roots:
        try:
            if file.is_relative_to(root):
                return file
        except (AttributeError, ValueError):
            pass
    raise RuntimeError(
        f"{label} 实际导入的是 {file}，不在 sdk_paths 里"
        f"（{', '.join(str(p) for p in roots)}）。"
        "裸 import 落到了别的副本，请检查 sdk_paths / 环境变量。")


def _import(module: str, label: str):
    ensure_sdk_paths()
    try:
        mod = importlib.import_module(module)
    except ImportError as exc:
        raise RuntimeError(
            f"未安装 {label}（{module}）。装进运行环境，或在 "
            f"config/hardware.yaml 的 sdk_paths 指向源码目录。") from exc
    verify_origin(mod, label)
    return mod


def pose(name: str, ctx, *, source: str = "arm") -> List[float]:
    """取 7 关节位姿；未配置时跳过本项（不猜角度）。"""
    raw = section(source).get(name) or []
    if len(raw) != 7:
        ctx.skip(f"config/hardware.yaml 未配置 {source}.{name}（需要 7 个关节角）")
    return [float(x) for x in raw]


# ═════════════════════════════════════════════════════════════════════════════
#  机械臂 —— litearm-python
# ═════════════════════════════════════════════════════════════════════════════
#: 状态采样周期 / 心跳周期（秒）。采样读 SDK 读线程缓存的状态帧，不额外要帧。
STATE_SAMPLE_S = 0.5
STATE_HEARTBEAT_S = 2.0


def _status_fields(state, port: str) -> dict:
    """`RobotState` -> 上位机故障页要的扁平字段（事件协议的一部分）。"""
    joint_fault = int(getattr(state, "joint_fault", 0) or 0)
    return {
        "online": True,
        "port": str(port or ""),
        "n": int(getattr(state, "n", 0) or 0),
        "mode": int(getattr(state, "mode", 0) or 0),
        "mode_name": str(getattr(state, "mode_name", "") or ""),
        "enabled": bool(getattr(state, "enabled", False)),
        "flags": int(getattr(state, "flags", 0) or 0),
        "flag_names": [str(x) for x in (getattr(state, "flag_names", None) or [])],
        "joint_fault": joint_fault,
        "fault_axes": [i for i in range(16) if joint_fault & (1 << i)],
        "fault_reason": [int(x) for x in (getattr(state, "fault_reason", None) or [])],
        "drop_hold_reason": int(getattr(state, "drop_hold_reason", 0) or 0),
        "fault_detail_available": bool(
            getattr(state, "fault_detail_available", False)),
        "has_fault_detail": False,
    }


def _fault_detail_fields(arm) -> dict:
    """`Arm.get_fault_detail()`（固件 1.12.3 的 0x51）-> 扁平字段。"""
    getter = getattr(arm, "get_fault_detail", None)
    if not callable(getter):
        return {}
    try:
        detail = getter(timeout=0.6)
    except TypeError:
        detail = getter()
    return {
        "fault_tick": int(getattr(detail, "fault_tick", 0) or 0),
        "fault_cause": int(getattr(detail, "fault_cause", 0) or 0),
        "fault_reason": [int(x) for x in
                         (getattr(detail, "fault_reason", None) or [])],
        "drop_hold_reason": int(getattr(detail, "drop_hold_reason", 0) or 0),
    }


class _ArmStateSampler(threading.Thread):
    """把机械臂状态（重点是故障位与原因）推给上位机。

    运行期间上位机不能自己开串口（子进程持有设备），所以由测试项这一侧采样：
    0.5 s 读一次 SDK 缓存的状态帧，状态变化或每 2 s 发一条 `arm_state` 事件。
    只有出现断轴且固件支持 `0x51` 时才主动查一次故障详情（按断轴位图去重）。
    """

    def __init__(self, arm, emit, port: str):
        super().__init__(name="bench-arm-state", daemon=True)
        self._arm = arm
        self._emit = emit
        self._port = str(port or "")
        # ⚠ 不能叫 `_stop`：`threading.Thread` 自己有一个内部方法 `_stop()`，
        # 3.12 的 `join()` 会调用它；把实例属性覆盖成 Event 会让 join 抛
        # `TypeError: 'Event' object is not callable`（CI 的 3.12 抓到，
        # 本机 3.13 因实现变更没有这条路径）。
        self._stop_evt = threading.Event()
        self._lock = threading.Lock()
        self._last_fp = None
        self._last_emit = 0.0
        #: 故障详情按**断轴位图**缓存：1.12.3 的状态帧不带原因，只有 0x51 带；
        #: 位图没变就必须复用上次查到的详情，否则心跳帧会把原因抹成空。
        self._detail_axes = None
        self._detail: dict = {}
        self._detail_retry_at = 0.0

    def stop(self) -> None:
        self._stop_evt.set()

    def run(self) -> None:
        while not self._stop_evt.wait(STATE_SAMPLE_S):
            self.sample()

    def sample(self, *, force: bool = False) -> None:
        """采一帧并（在变化或心跳到点时）发出。任何异常都不外溢。"""
        with self._lock:
            fields = self._read()
            if fields is None:
                return
            now = time.monotonic()
            fp = self._fingerprint(fields)
            if fields["joint_fault"] and fields["fault_detail_available"]:
                # 只在位图变化时查一次 0x51；查到的详情按位图缓存，并在**每一帧**
                # 重新合并 —— 1.12.3 的被动状态帧 reasons 恒为空。
                if (self._detail_axes != fields["joint_fault"]
                        and now >= self._detail_retry_at):
                    try:
                        detail = _fault_detail_fields(self._arm)
                    except Exception:            # noqa: BLE001 —— 采样绝不打断测试
                        detail = {}
                    if detail:
                        self._detail_axes = fields["joint_fault"]
                        self._detail = detail
                    else:
                        self._detail_retry_at = now + 2.0   # 稍后重试，不刷链路
                if (self._detail_axes == fields["joint_fault"]
                        and self._detail):
                    detail = self._detail
                    fields["has_fault_detail"] = True
                    fields["detail"] = dict(detail)
                    reasons = detail.get("fault_reason") or []
                    if reasons:
                        fields["fault_reason"] = list(reasons)
                    drop = int(detail.get("drop_hold_reason") or 0)
                    if drop:
                        fields["drop_hold_reason"] = drop
                    fp = self._fingerprint(fields)
            else:
                self._detail_axes = None
                self._detail = {}
                self._detail_retry_at = 0.0
            if (not force and fp == self._last_fp
                    and now - self._last_emit < STATE_HEARTBEAT_S):
                return
            self._last_fp = fp
            self._last_emit = now
            try:
                self._emit(dict(fields))
            except Exception:                    # noqa: BLE001
                pass

    def _read(self):
        try:
            msg = self._arm.get_state(refresh=False, timeout=0.3)
        except TypeError:
            try:
                msg = self._arm.get_state()
            except Exception:                    # noqa: BLE001
                return None
        except Exception:                        # noqa: BLE001
            return None
        state = getattr(msg, "value", msg)
        if state is None:
            return None
        try:
            return _status_fields(state, self._port)
        except Exception:                        # noqa: BLE001
            return None

    @staticmethod
    def _fingerprint(fields: dict) -> tuple:
        return (fields["mode"], fields["enabled"], fields["flags"],
                fields["joint_fault"], tuple(fields["fault_reason"]),
                fields["drop_hold_reason"])


@contextmanager
def arm_session(ctx, *, enable: bool = True):
    cfg = section("arm")
    litearm = _import("litearm", "litearm-python")
    ctx.info(f"SDK litearm: {Path(str(litearm.__file__)).parent}")
    configured = str(cfg.get("port") or "").strip()
    port = resolve_arm_port(configured)
    if configured and not port:
        ctx.warn(f"配置的串口不存在：{configured}；改为自动探测 STM32")
    resolved = port or (litearm.find_cdc_port() or "")
    if not resolved:
        raise RuntimeError(
            "未找到 STM32 CDC（1d50:606f）：检查 USB 线/供电，"
            "或在 config/hardware.yaml 的 arm.port 指定串口")
    ctx.info(f"串口：{resolved}")
    arm = litearm.Arm(port=resolved).connect()

    def on_stop(reason: str) -> None:
        try:
            arm.emergency_stop()
            ctx.warn(f"急停已下发：{reason}")
        except Exception as exc:                 # noqa: BLE001
            ctx.error(f"急停下发失败：{exc.__class__.__name__}: {exc}")

    # 运行期间上位机不能自己开串口，故障状态由这里推过去。
    emit_event = getattr(ctx, "emit_event", None)
    sampler = None
    if callable(emit_event):
        def _emit_state(fields: dict) -> None:
            emit_event("arm_state", **fields)

        sampler = _ArmStateSampler(arm, _emit_state, resolved)
        sampler.start()
        sampler.sample(force=True)               # 会话一开就给界面一帧

    ctx.on_safety_stop(on_stop)
    try:
        if enable:
            arm.enable()
        yield arm
    finally:
        if sampler is not None:
            sampler.stop()
            sampler.join(timeout=1.0)
            sampler.sample(force=True)           # 关会话前抓最后一帧（含故障详情）
        ctx.clear_safety_stop()
        try:
            arm.close()
        except Exception:                        # noqa: BLE001
            pass
        if callable(emit_event):
            try:
                emit_event("arm_state", online=False, port=resolved)
            except Exception:                    # noqa: BLE001
                pass


def move_near(ctx, arm, target, *, speed: float = 0.2,
              tol: float = 0.06) -> bool:
    """摆到一个大姿态目标：容差比 SDK 默认 q_tol=0.03 宽。

    J2 在折叠位姿有约 0.04 rad 的重力静差，按 0.03 判永远“未到位”，
    movej 会 15 s 超时。这里：已在 tol 内直接跳过；超时但实测误差在 tol 内也继续。
    返回是否真的发了 movej。
    """
    q_now = q_of(arm)
    err = max((abs(a - b) for a, b in zip(q_now, target)), default=0.0)
    if err <= tol:
        ctx.info(f"已在目标位姿 {err:.3f} rad 内（容差 {tol:g}），跳过 movej")
        return False
    try:
        arm.movej(target, speed=speed)
        return True
    except Exception as exc:                     # noqa: BLE001
        q_now = q_of(arm)
        err = max((abs(a - b) for a, b in zip(q_now, target)), default=0.0)
        if err <= tol:
            ctx.warn(f"movej 未到位（{err:.3f} rad ≤ {tol:g}），继续")
            return True
        raise exc


def resolve_arm_port(configured: str) -> str:
    """配置的串口存在就用它；不存在返回空串（交给 SDK 自动探测）。

    板子重新枚举/换板后 by-id 的序列号会变；硬钉旧路径会直接 ENOENT。
    """
    text = str(configured or "").strip()
    return text if text and Path(text).exists() else ""


def state_of(arm, timeout: float = 1.0):
    return arm.get_status_now(timeout=timeout).value


def q_of(arm, timeout: float = 1.0) -> List[float]:
    return [float(v) for v in state_of(arm, timeout=timeout).q]


def tcp_of(arm, timeout: float = 0.6):
    """当前 TCP 的 (x, y, z)（米）；读不到返回 None。"""
    try:
        value = arm.get_tcp(timeout=timeout).value
    except Exception:                            # noqa: BLE001
        return None
    if not value:
        return None
    return [float(v) for v in value[:3]]


# ═════════════════════════════════════════════════════════════════════════════
#  夹爪 —— litegrip-python
# ═════════════════════════════════════════════════════════════════════════════
@contextmanager
def gripper_session(ctx, *, enable: bool = True):
    cfg = section("gripper")
    litegrip = _import("litegrip", "litegrip-python")
    ctx.info(f"SDK litegrip: {Path(str(litegrip.__file__)).parent}")
    gripper = litegrip.LiteGrip(
        channel=str(cfg.get("channel") or "can0"),
        can_id=int(cfg.get("can_id") or 0x08),
    )
    try:
        gripper.connect()
        calibration = str(cfg.get("calibration") or "")
        loaded = gripper.load_calibration(path=calibration or None)
        # 新版有 config.calibrated；旧版没有这个字段，退回 load_calibration 的返回值。
        calibrated = getattr(gripper.config, "calibrated", None)
        if calibrated is False or (calibrated is None and loaded is False):
            raise RuntimeError(
                "夹爪没有可用标定，拒绝盲动；请在 config/hardware.yaml 配 "
                "gripper.calibration")
        if enable:
            result = gripper.enable()
            if not bool(getattr(result, "ok", False)):
                raise RuntimeError(
                    f"夹爪使能失败（尝试 {getattr(result, 'tries', '?')} 次）")

        def on_stop(reason: str) -> None:
            try:
                gripper.stop()
                ctx.warn(f"夹爪已停止（{reason}）")
            except Exception as exc:             # noqa: BLE001
                ctx.error(f"夹爪停止失败：{exc.__class__.__name__}: {exc}")

        ctx.on_safety_stop(on_stop)
        try:
            yield gripper
        finally:
            ctx.clear_safety_stop()
    finally:
        try:
            gripper.disconnect()
        except Exception:                        # noqa: BLE001
            pass


# ═════════════════════════════════════════════════════════════════════════════
#  灵巧手 —— linkerbot（绕开顶层 __init__ 的 scipy/pydantic 依赖）
# ═════════════════════════════════════════════════════════════════════════════
_HAND_DRIVERS = {"l6": "L6", "o6": "O6"}
_HAND_ROOT: Dict[str, Any] = {}


def _hand_root() -> Path:
    """`linkerbot` 包目录，不执行它的顶层 `__init__`（会拖入 scipy/pydantic）。"""
    if "path" in _HAND_ROOT:
        return _HAND_ROOT["path"]
    existing = sys.modules.get("linkerbot")
    if existing is not None and getattr(existing, "__path__", None):
        path = Path(list(existing.__path__)[0])
        _HAND_ROOT["path"] = path
        return path
    ensure_sdk_paths()
    spec = importlib.util.find_spec("linkerbot")
    if spec is None or not spec.submodule_search_locations:
        raise RuntimeError(
            "未安装 LinkerHand SDK（linkerbot）。装进运行环境，或在 "
            "config/hardware.yaml 的 sdk_paths 指向源码目录。")
    path = Path(list(spec.submodule_search_locations)[0])
    roots = sdk_paths()
    if roots and not any(path.is_relative_to(root) for root in roots):
        raise RuntimeError(
            f"linkerbot 实际来自 {path}，不在 sdk_paths 里；"
            "裸 import 落到了别的副本。")
    _HAND_ROOT["path"] = path
    return path


def _load_hand_class(driver: str, class_name: str):
    module_name = f"linkerbot.hand.{driver}"
    if module_name not in sys.modules:
        root = _hand_root()
        for name, child in (("linkerbot", root), ("linkerbot.hand", root / "hand")):
            if name not in sys.modules:
                module = types.ModuleType(name)
                module.__path__ = [str(child)]
                sys.modules[name] = module
        importlib.import_module(module_name)
    return getattr(sys.modules[module_name], class_name)


@contextmanager
def hand_session(ctx):
    cfg = section("hand")
    driver = str(cfg.get("driver") or "l6").lower()
    class_name = _HAND_DRIVERS.get(driver)
    if class_name is None:
        raise RuntimeError(f"不支持的灵巧手驱动：{driver}（可用 l6 / o6）")
    hand_cls = _load_hand_class(driver, class_name)
    module = sys.modules.get(f"linkerbot.hand.{driver}")
    if module is not None:
        ctx.info(f"SDK linkerbot: {Path(str(module.__file__)).parent}")
    hand = hand_cls(
        side=str(cfg.get("side") or "left"),
        interface_name=str(cfg.get("interface") or "can0"),
    )
    # 灵巧手没有硬件急停；停止后不再下发新帧就是最安全的动作。
    def on_stop(reason: str) -> None:
        ctx.warn(f"灵巧手停止下发（{reason}）")

    ctx.on_safety_stop(on_stop)
    try:
        yield hand
    finally:
        ctx.clear_safety_stop()
        try:
            hand.close()
        except Exception:                        # noqa: BLE001
            pass


# ═════════════════════════════════════════════════════════════════════════════
#  单电机 / CAN —— litegrip.can（DM 电机协议）
# ═════════════════════════════════════════════════════════════════════════════
@contextmanager
def motor_bus(ctx, *, can_id: int | None = None):
    cfg = section("motor")
    can = _import("litegrip.can", "litegrip-python 的 CAN 子包")
    ctx.info(f"SDK litegrip.can: {Path(str(can.__file__)).parent}")
    channel = str(cfg.get("channel") or "can0")
    transport = can.CanTransport(channel)
    controller = None
    try:
        transport.open()
        controller = can.MotorController(transport)
        motor_type = getattr(can.MotorType, str(cfg.get("type") or "DM4310"))
        motor = controller.add_motor(
            can_id=int(can_id if can_id is not None else cfg.get("can_id") or 1),
            motor_type=motor_type)

        def on_stop(reason: str) -> None:
            try:
                controller.disable(motor)
                ctx.warn(f"电机已失能（{reason}）")
            except Exception as exc:             # noqa: BLE001
                ctx.error(f"电机失能失败：{exc.__class__.__name__}: {exc}")

        ctx.on_safety_stop(on_stop)
        try:
            yield controller, motor
        finally:
            ctx.clear_safety_stop()
    finally:
        # MotorController.close() 会关掉 transport。
        try:
            if controller is not None:
                controller.close()
            else:
                transport.close()
        except Exception:                        # noqa: BLE001
            pass
