# -*- coding: utf-8 -*-
"""测试项共用的硬件会话。

本台架只测整臂，硬件层只用一套 SDK：

- 机械臂：`litearm-python`（`import litearm`，STM32 USB CDC）

配置在 `config/hardware.yaml`；SDK 装在环境里，或用 `sdk_paths` 指向源码目录。

安全约定：

- 会话打开时注册 `ctx.on_safety_stop`，关闭前注销；
- 除了收尾项，**不要**在正常返回路径上失能机械臂；
- 采集类会话 `enable=False`，绝不能让只读检查使能电机。
"""
from __future__ import annotations

import importlib
import math
import os
import sys
import threading
import time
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

    本机有两份同名包时，裸 import 会落到错的那份（实测发生过）。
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
def arm_session(ctx, *, enable: bool = True, apply_ee_payload: bool = True):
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
        if apply_ee_payload:
            apply_payload(arm, ctx)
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


def apply_payload(arm, ctx) -> None:
    """把末端质量/质心写进固件（0x28 item 4/5）。

    `end_effector.mass_kg` 为空/None = 不写，保持固件当前 payload；
    显式填 0 表示写入零负载。`com_m` 在法兰坐标系，单位 m。

    固件会把 mass 静默钳到 [0, 20]、com 逐轴钳到 [-1, 1]；这里先严格校验，
    避免"配置写错了但 ACK 成功、实际被钳制"。
    """
    cfg = section("end_effector")
    raw_mass = cfg.get("mass_kg")
    if raw_mass is None or str(raw_mass).strip() == "":
        return
    try:
        mass = float(raw_mass)
    except (TypeError, ValueError):
        raise RuntimeError(f"end_effector.mass_kg 不是数值：{raw_mass!r}") from None
    raw_com = cfg.get("com_m")
    if raw_com in (None, ""):
        raw_com = [0.0, 0.0, 0.0]
    if not isinstance(raw_com, (list, tuple)) or len(raw_com) != 3:
        raise RuntimeError("end_effector.com_m 需要 3 个数（法兰坐标系，单位 m）")
    try:
        com = [float(v) for v in raw_com]
    except (TypeError, ValueError):
        raise RuntimeError(f"end_effector.com_m 不是数值：{raw_com!r}") from None
    if not math.isfinite(mass) or not 0.0 <= mass <= 20.0:
        raise RuntimeError("end_effector.mass_kg 需在 [0, 20] kg")
    if any(not math.isfinite(v) or not -1.0 <= v <= 1.0 for v in com):
        raise RuntimeError("end_effector.com_m 每轴需在 [-1, 1] m")
    ctx.info(f"末端负载：m={mass:g} kg，com=({com[0]:g}, {com[1]:g}, {com[2]:g}) m")
    arm.set_payload(mass, tuple(com))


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


def check_gravity(ctx, arm) -> str:
    """校验固件安装方向（gravity 向量）与 `arm.gravity` 配置一致。

    返回空串 = 通过；否则返回可直接 `ctx.fail()` 的原因。
    零重力/重力前馈都只认固件这个向量：装向填错时零重力会朝错误方向补偿，
    连 J1（重力中性轴）都会被转起来，臂当场倒伏。所以在任何运动之前拦。
    """
    cfg = section("arm")
    raw = cfg.get("gravity")
    if not raw:
        return ""
    try:
        want = [float(v) for v in raw]
    except (TypeError, ValueError):
        return f"config arm.gravity 不是数值列表：{raw!r}"
    if len(want) != 3:
        return f"config arm.gravity 需 3 个分量，实际 {len(want)}"
    have = [float(arm.get_ff_scalar(6, k).value) for k in range(3)]
    tol = float(cfg.get("gravity_tol") or 0.5)
    ctx.info("固件重力向量（安装方向）：" + " ".join(f"{v:+.3f}" for v in have)
             + "；配置：" + " ".join(f"{v:+.3f}" for v in want))
    diff = max(abs(a - b) for a, b in zip(have, want))
    if diff > tol:
        return ("固件重力向量与配置安装方向不符（最大偏差 "
                f"{diff:.2f} m/s² > {tol:g}）：零重力会朝错误方向补偿、"
                "臂会倒伏。请用 litearm-tool-stm32 的「安装方向」页改成实际"
                "装向（正装 = 0,0,-9.81），或修改 config/hardware.yaml 的 "
                "arm.gravity")
    return ""


def ensure_inside_limits(ctx, arm, *, home_timeout: float = 60.0) -> bool:
    """当前位形越过固件软限位时，先执行固件 home()（允许越限起步）。

    失能后 J4 会因自重滚到软限位外；下一个 `movej` 若带着越限的起点/目标，
    会停在原地直到超时。固件 `home()` 的软限位只约束**目标**（零位在限内），
    允许从越限起点回到零位，所以这里用它恢复。
    """
    try:
        params = arm.params.all_joint_params()
        q = q_of(arm)
    except Exception as exc:                     # noqa: BLE001
        ctx.warn(f"检查软限位失败：{exc.__class__.__name__}: {exc}")
        return False
    if len(params) != len(q):
        ctx.warn(f"软限位检查跳过：参数 {len(params)} 组，q {len(q)} 个")
        return False
    bad = []
    for index, (param, value) in enumerate(zip(params, q), 1):
        lo, hi = float(param.q_min), float(param.q_max)
        if value < lo or value > hi:
            bad.append(f"J{index}={value:+.4f}∉[{lo:+.4f},{hi:+.4f}]")
    if not bad:
        return False
    ctx.warn("当前位形越过软限位，先执行固件 home()：" + "，".join(bad))
    arm.home(timeout=home_timeout)
    ctx.info("回零完成，继续后续动作")
    return True


def tcp_of(arm, timeout: float = 0.6):
    """当前 TCP 的 (x, y, z)（米）；读不到返回 None。"""
    try:
        value = arm.get_tcp(timeout=timeout).value
    except Exception:                            # noqa: BLE001
        return None
    if not value:
        return None
    return [float(v) for v in value[:3]]


def joint_velocity_limits(arm, timeout: float = 1.0) -> List[float]:
    """读固件逐关节 `vel_max`（0x0E -> RSP_JOINT_MOTION）。

    这是轨迹回放的硬件速度包络，不是 `arm.speed`（movej 倍率）。旧固件没有
    0x0E 时会抛异常，调用方应降级到保守上限。
    """
    getter = getattr(getattr(arm, "params", None), "get_joint_motion", None)
    if not callable(getter):
        raise RuntimeError("SDK 不支持 JointParams.get_joint_motion")
    n = int(getattr(arm, "n", 0) or 0)
    return [float(getter(index, timeout=timeout).value.vel_max)
            for index in range(n)]


def trajectory_peak_dq(dqs) -> List[float]:
    """轨迹逐关节峰值 |dq|（rad/s）。"""
    rows = list(dqs or [])
    if not rows:
        return []
    n = len(rows[0])
    return [max(abs(float(row[i])) for row in rows) for i in range(n)]


def trajectory_speed_cap(vel_limits, peak_dq):
    """返回 `(最大时间倍率, 限制关节索引)`；轨迹无运动返回 None。

    回放把轨迹 `dq` 乘以倍率；要不超过固件 `vel_max`，倍率上限就是
    `min(vel_max[i] / peak_dq[i])`。
    """
    best = None
    for index, (vel, peak) in enumerate(zip(vel_limits, peak_dq)):
        peak = float(peak)
        if peak <= 1e-6:
            continue
        ratio = float(vel) / peak
        if best is None or ratio < best[0]:
            best = (ratio, index)
    return best

