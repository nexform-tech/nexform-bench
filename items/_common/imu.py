# -*- coding: utf-8 -*-
"""末端 IMU（维特 WT9011DCL USB 接收器）与方向判定用的数学。

方向检查测试项用它把「编码器动了多少」升级成「末端真的绕该关节轴转了多少」：
单关节步进 δ 时，末端是刚体绕该关节轴转 δ；IMU 四元数差分给出体坐标旋转
矢量 w，与纯 numpy 正运动学在起步位形算出的期望轴同向即正确。

数据来源与安装标定
------------------
- 传感器：维特 WT9011DCL，USB 接收器 VID:PID ``1915:521A``，115200 8N1。
- 安装旋转 ``R_flange_sensor`` 只随**支架/装法**变化；换夹爪、换支架或换
  传感器时必须重新标定（见 :func:`calibrate` / :func:`save_mount`）。
- 本机内置 2026-12-02 在 ``Litearm1.14.2-7J`` 上标定的值；外部
  ``var/imu_mount.json`` 优先。标定不可靠时测试项必须判失败，不能把
  「解不唯一」当成方向正确。

本模块**只依赖 numpy 与 pyserial**，不依赖旧产线上位机仓库。
"""
from __future__ import annotations

import itertools
import json
import math
import pathlib
import struct
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

# ═════════════════════════════════════════════════════════════════════════════
#  维特 WT9011DCL USB 接收器（同步寄存器读）
# ═════════════════════════════════════════════════════════════════════════════

USB_ADAPTER_ID = (0x1915, 0x521A)
IMU_BAUDRATE = 115200
_REG_MODE = 0x96
_REG_MOTION = 0x34
_REG_QUAT = 0x51
_PACKET_SIZE = 20
_DATA_HEADER = 0x61
_REG_HEADER = 0x71
_ACCEL_SCALE = 16.0 / 32768.0
_GYRO_SCALE = 2000.0 / 32768.0
_QUAT_SCALE = 1.0 / 32768.0

DEFAULT_CAL_Q_DEG = "0,15,15,-15,15,10,15"

#: 内置标定：2026-12-02 19:49 在 Litearm1.14.2-7J 上完成（gap=6.8）。
#: 这是「传感器→法兰」的安装旋转，只随支架/装法变化。
BUILTIN_MOUNT = {
    "source": "builtin",
    "created": "2026-12-02T19:49:51+0800",
    "R_flange_sensor": (
        (0.9894399907723599, -0.13703662998131735, -0.04721722888685426),
        (0.13786469895626507, 0.9903414438839847, 0.014735986817335131),
        (0.04474180865911112, -0.02108996370660084, 0.998775942836412),
    ),
    "convention": 1,
    "cal_q_deg": [-0.121, 14.908, 14.983, -15.027, 14.764, 10.043, 14.808],
    "gap": 6.815546986865244,
    "residual_rad": 0.020033091513942947,
    "second_best_rad": 0.13653647650544953,
    "signs": [1, 1, 1, 1, 1, 1, 1],
}

#: 标定解的唯一性下限：次优残差 / 最优残差。低于它说明姿态不够弯或轴共线。
MIN_SOLVE_GAP = 3.0
#: 单步实测转角与指令转角的允许比例区间。
IMU_MIN_TRAVEL_RATIO = 0.5
IMU_MAX_TRAVEL_RATIO = 1.6
#: 实测旋转矢量与期望轴的最小 |cos|。
MIN_AXIS_COS = 0.5


class ImuError(RuntimeError):
    """IMU 打不开、寄存器无应答或数据无效。"""


@dataclass
class ImuSnapshot:
    quat: np.ndarray
    accel_g: np.ndarray
    gyro_dps: np.ndarray
    t: float


def find_imu_port() -> Optional[str]:
    """按 VID:PID 找维特 USB 接收器；多个时让调用方用 ``--imu-port`` 指定。"""
    from serial.tools.list_ports import comports

    hits = [p.device for p in comports() if (p.vid, p.pid) == USB_ADAPTER_ID]
    if len(hits) > 1:
        raise ImuError("发现多个维特 USB 接收器：" + "、".join(hits)
                       + "，请用 imu.port 指定")
    return hits[0] if hits else None


class WitMotionUSB:
    """USB 接收器：命令 ``FF AA 27 <reg> 00``，应答 ``55 71 <addr> <8×i16>``。"""

    def __init__(self, port: str = "", *, log: Optional[Callable] = None):
        self.port = str(port or "")
        self._ser = None
        self._buf = bytearray()
        self._log = log or (lambda *_a, **_k: None)

    def open(self) -> "WitMotionUSB":
        import serial

        port = self.port or find_imu_port()
        if not port:
            raise ImuError(
                "没找到维特 USB 接收器（VID:PID 0x1915:0x521A）；"
                "请插好接收器或在 config/hardware.yaml 的 imu.port 指定")
        kwargs = dict(port=port, baudrate=IMU_BAUDRATE, timeout=0.05,
                      write_timeout=1.0)
        try:
            ser = serial.Serial(exclusive=True, **kwargs)
        except (TypeError, ValueError, OSError):
            ser = serial.Serial(**kwargs)
        ser.reset_input_buffer()
        self._ser = ser
        self.port = port
        self._buf.clear()
        self._log(f"IMU：已打开 USB 接收器 {port}")
        return self

    def close(self) -> None:
        ser, self._ser = self._ser, None
        if ser is not None:
            try:
                ser.close()
            except Exception:                    # noqa: BLE001
                pass

    def __enter__(self) -> "WitMotionUSB":
        return self.open()

    def __exit__(self, *_exc) -> None:
        self.close()

    def read_mode(self, attempts: int = 2) -> int:
        last = None
        for _ in range(max(1, attempts)):
            try:
                return int(self._request(_REG_MODE)[0])
            except ImuError as exc:
                last = exc
        raise ImuError(f"传感器没有回复输出模式查询：{last}")

    def read_quaternion(self) -> np.ndarray:
        vals = self._request(_REG_QUAT)
        q = np.asarray(vals[:4], dtype=float) * _QUAT_SCALE
        norm = float(np.linalg.norm(q))
        if not np.isfinite(norm) or norm < 1e-6:
            raise ImuError(f"四元数无效：{q.tolist()}")
        return q / norm

    def read_motion(self) -> Tuple[np.ndarray, np.ndarray]:
        vals = self._request(_REG_MOTION)
        return (np.asarray(vals[:3], dtype=float) * _ACCEL_SCALE,
                np.asarray(vals[3:6], dtype=float) * _GYRO_SCALE)

    def snapshot(self) -> ImuSnapshot:
        quat = self.read_quaternion()
        accel, gyro = self.read_motion()
        return ImuSnapshot(quat=quat, accel_g=accel, gyro_dps=gyro,
                           t=time.monotonic())

    def _discard_input(self) -> None:
        try:
            n = int(self._ser.in_waiting)
        except Exception:                        # noqa: BLE001
            n = 0
        if n > 0:
            self._ser.read(n)

    def _request(self, address: int, timeout: float = 1.0,
                 attempts: int = 2) -> Tuple[int, ...]:
        if self._ser is None:
            raise ImuError("USB 接收器尚未打开")
        last = None
        for _ in range(max(1, attempts)):
            self._discard_input()
            self._ser.write(bytes((0xFF, 0xAA, 0x27, int(address) & 0xFF, 0)))
            deadline = time.monotonic() + float(timeout)
            while time.monotonic() < deadline:
                chunk = self._ser.read(self._ser.in_waiting or 1)
                if chunk:
                    reply = self._feed(chunk, address)
                    if reply is not None:
                        return reply
            last = ImuError(f"寄存器 0x{address:02X} 回复超时")
        raise ImuError(str(last))

    def _feed(self, chunk: bytes, want_address: int):
        self._buf.extend(chunk)
        while len(self._buf) >= 2:
            if self._buf[0] != 0x55 or self._buf[1] not in (_DATA_HEADER,
                                                            _REG_HEADER):
                del self._buf[0]
                continue
            if len(self._buf) < _PACKET_SIZE:
                return None
            packet = bytes(self._buf[:_PACKET_SIZE])
            del self._buf[:_PACKET_SIZE]
            if packet[1] != _REG_HEADER:
                continue
            address = struct.unpack_from("<H", packet, 2)[0]
            if address == int(want_address):
                return struct.unpack_from("<8h", packet, 4)
        return None


# ═════════════════════════════════════════════════════════════════════════════
#  四元数 / 正运动学 / 安装标定
# ═════════════════════════════════════════════════════════════════════════════

#: 正运动学参数取自 ``assets/litearm7.xml``，与 MuJoCo ``mj_forward`` 对拍
#: 200 组随机位形：关节轴/法兰旋转最大差 < 1e-14。
#: 顺序 base_link → joint1..joint7 → ee_link；euler 约定 R = Rz(z)Ry(y)Rx(x)。
#: 换 URDF/连杆几何后必须同步这两项。
_FK_BODIES = (
    ((0.0, 0.0, 0.06975), (0.0, 0.0, 0.0), (0.0, 0.0, 1.0)),          # joint1
    ((0.0, 0.0, 0.0635), (1.5708, 0.0, -1.5708), (0.0, 0.0, 1.0)),    # joint2
    ((0.0, 0.1135, 0.0), (1.5708, 0.0, 3.1416), (0.0, 0.0, 1.0)),     # joint3
    ((0.038, 0.0, 0.186), (1.5708, 0.0, 0.0), (0.0, 0.0, 1.0)),       # joint4
    ((-0.038, 0.08545, 0.0), (1.5708, 0.0, 3.1416), (0.0, 0.0, 1.0)), # joint5
    ((0.0, 0.0, 0.13705), (1.5708, 0.0, 0.0), (0.0, 0.0, -1.0)),      # joint6
    ((0.0, 0.074, 0.0), (1.5708, 0.0, 1.5708), (0.0, 0.0, 1.0)),      # joint7
    ((0.05375, 0.0, 0.0), (0.0, 1.5708, 0.0), None),                  # ee_link
)


def _rot_x(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]], float)


def _rot_y(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]], float)


def _rot_z(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]], float)


def _euler_xyz(e: Sequence[float]) -> np.ndarray:
    x, y, z = e
    return _rot_z(z) @ _rot_y(y) @ _rot_x(x)


def _rot_axis(axis: Sequence[float], q: float) -> np.ndarray:
    a = np.asarray(axis, float)
    a = a / np.linalg.norm(a)
    k = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]], float)
    return np.eye(3) + math.sin(q) * k + (1 - math.cos(q)) * (k @ k)


def fk_frames(q_rad: Sequence[float]) -> Tuple[np.ndarray, np.ndarray]:
    """返回 ``(7 个关节轴 in 基座系, 法兰→基座旋转矩阵)``。"""
    q = np.asarray(q_rad, float)
    p = np.zeros(3)
    r = np.eye(3)
    axes: List[np.ndarray] = []
    for i, (pos, eul, axis) in enumerate(_FK_BODIES):
        p = p + r @ np.asarray(pos, float)
        re = _euler_xyz(eul)
        if axis is not None:
            axes.append(r @ re @ np.asarray(axis, float))
            qi = float(q[i]) if i < q.size else 0.0
            r = r @ re @ _rot_axis(axis, qi)
        else:
            r = r @ re
    return np.asarray(axes, float), r


def _quat_mul(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return np.array([
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    ], dtype=float)


def _quat_conj(q: np.ndarray) -> np.ndarray:
    return np.array([q[0], -q[1], -q[2], -q[3]], dtype=float)


def delta_rotvec(q_before: np.ndarray, q_after: np.ndarray) -> np.ndarray:
    """``q_before⁻¹⊗q_after`` 的旋转矢量，表达在 q_before 的体坐标系。"""
    d = _quat_mul(_quat_conj(np.asarray(q_before, float)),
                  np.asarray(q_after, float))
    if d[0] < 0:
        d = -d
    v = d[1:]
    norm = float(np.linalg.norm(v))
    angle = 2.0 * math.atan2(norm, float(np.clip(d[0], -1.0, 1.0)))
    if norm < 1e-12:
        return np.zeros(3)
    return v * (angle / norm)


def gravity_convention_sign(w_quat: np.ndarray, g_before: np.ndarray,
                            g_after: np.ndarray) -> Optional[int]:
    """四元数差分整体符号（+1 表示无需翻转）。

    固定世界向量在体坐标里的变化满足 Δg ≈ −w×g，所以
    ``w_phys·(g_before×g_after) < 0``；``w_quat = c·w_phys`` 时返回
    ``−sign(dot)``。重力几乎不变时返回 ``None``。
    """
    cross = np.cross(np.asarray(g_before, float), np.asarray(g_after, float))
    if float(np.linalg.norm(cross)) < 1e-4:
        return None
    dot = float(np.dot(np.asarray(w_quat, float), cross))
    if abs(dot) < 1e-9:
        return None
    return -1 if dot > 0 else 1


def _kabsch(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    h = x.T @ y
    u, _s, vt = np.linalg.svd(h)
    d = np.eye(3)
    d[2, 2] = np.sign(np.linalg.det(vt.T @ u.T))
    return vt.T @ d @ u.T


def solve_mount(axes: np.ndarray, steps: np.ndarray,
                w_body: np.ndarray) -> Tuple[np.ndarray, np.ndarray, float, float, float]:
    """2^N 符号搜索 + Kabsch。返回 ``(M, signs, residual, second, gap)``。"""
    axes = np.asarray(axes, float)
    steps = np.asarray(steps, float)
    w = np.asarray(w_body, float)
    n = len(axes)
    best = []
    for signs in itertools.product((1, -1), repeat=n):
        s = np.asarray(signs, float)
        x = (s * steps)[:, None] * axes
        r = _kabsch(x, w)
        res = float(np.sqrt(np.mean(np.sum((w - (r @ x.T).T) ** 2, axis=1))))
        best.append((res, s, r))
    best.sort(key=lambda t: t[0])
    res, s, r = best[0]
    second = best[1][0] if len(best) > 1 else 0.0
    gap = second / max(res, 1e-12) if second > 0 else float("inf")
    return r, s, res, second, gap


def parse_cal_q(text: str) -> List[float]:
    """把 ``"0,15,15,-15,15,10,15"``（度）解析成 7 个弧度。"""
    vals = [float(v) for v in str(text).replace("，", ",").split(",") if v.strip()]
    if len(vals) != 7:
        raise ValueError(f"标定姿态需要 7 个角度，收到 {len(vals)} 个：{text!r}")
    return [math.radians(v) for v in vals]


def load_mount(path=None, *, log: Optional[Callable] = None) -> dict:
    """读安装标定；外部 JSON 优先，没有/读不了就用内置 ``BUILTIN_MOUNT``。"""
    note = log or (lambda *_a, **_k: None)
    if path:
        p = pathlib.Path(path).expanduser()
        if p.exists():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                return {
                    "source": str(p),
                    "path": str(p),
                    "R_flange_sensor": np.asarray(
                        raw["R_flange_sensor"], float).reshape(3, 3),
                    "convention": int(raw.get("convention", 1)),
                    "gap": float(raw.get("gap", 0.0) or 0.0),
                    "signs": [int(v) for v in (raw.get("signs") or [])],
                    "cal_q_deg": list(raw.get("cal_q_deg") or []),
                    "raw": raw,
                }
            except Exception as exc:             # noqa: BLE001
                note(f"IMU 标定文件读取失败（{p}）：{exc}；改用内置标定。", "warn")
        else:
            note(f"IMU 标定文件不存在（{p}）；使用内置标定。", "info")
    raw = dict(BUILTIN_MOUNT)
    return {
        "source": "builtin",
        "path": "",
        "R_flange_sensor": np.asarray(
            raw["R_flange_sensor"], float).reshape(3, 3),
        "convention": int(raw["convention"]),
        "gap": float(raw["gap"]),
        "signs": list(raw["signs"]),
        "cal_q_deg": list(raw["cal_q_deg"]),
        "raw": raw,
    }


def save_mount(path, *, R_flange_sensor, convention: int,
               cal_q_deg: Sequence[float], residual_rad: float,
               second_best_rad: float, signs: Sequence[int],
               per_joint: Sequence[dict], port: str = "") -> str:
    """保存安装标定 JSON；返回实际路径。"""
    p = pathlib.Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "format": "litearm-imu-mount-v1",
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "sensor": "witmotion WT9011DCL (USB)",
        "port": str(port or ""),
        "convention": int(convention),
        "cal_q_deg": [float(v) for v in cal_q_deg],
        "R_flange_sensor": np.asarray(R_flange_sensor, float).tolist(),
        "residual_rad": float(residual_rad),
        "second_best_rad": float(second_best_rad),
        "gap": float(second_best_rad / max(residual_rad, 1e-12)),
        "signs": [int(v) for v in signs],
        "per_joint": list(per_joint),
    }
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8")
    return str(p)


def imu_verdict(mount: dict, q_before: Sequence[float], step_rad: float,
                joint: int, snap_before: ImuSnapshot,
                snap_after: ImuSnapshot) -> dict:
    """用标定的安装旋转判这一步方向。返回 dict（ok/cos/...）。"""
    c = int(mount.get("convention", 1))
    w = c * delta_rotvec(snap_before.quat, snap_after.quat)
    try:
        axes, R_flange = fk_frames(q_before)
        R_fs = np.asarray(mount["R_flange_sensor"], float)
        m_body_from_base = R_fs.T @ R_flange.T
        expected = (m_body_from_base @ axes[int(joint)]) * float(step_rad)
    except Exception as exc:                     # noqa: BLE001
        return {"ok": False, "error": f"正运动学失败：{exc}"}
    wn = float(np.linalg.norm(w))
    en = float(np.linalg.norm(expected))
    step_abs = abs(float(step_rad))
    if step_abs < 1e-9 or wn < 1e-9 or en < 1e-9:
        return {"ok": False, "error": "位移过小，无法判定"}
    ratio = wn / step_abs
    cos = float(np.dot(w, expected) / (wn * en))
    cos = max(-1.0, min(1.0, cos))
    axis_err = math.degrees(math.acos(abs(cos)))
    ok = (IMU_MIN_TRAVEL_RATIO <= ratio <= IMU_MAX_TRAVEL_RATIO
          and abs(cos) >= MIN_AXIS_COS and cos > 0)
    c_step = gravity_convention_sign(
        delta_rotvec(snap_before.quat, snap_after.quat),
        snap_before.accel_g, snap_after.accel_g)
    return {
        "ok": bool(ok),
        "sign": 1 if cos > 0 else -1,
        "cos": cos,
        "axis_err_deg": round(axis_err, 2),
        "step_deg": round(math.degrees(step_abs), 2),
        "measured_deg": round(math.degrees(wn), 2),
        "ratio": round(ratio, 3),
        "convention": c,
        "c_step": c_step,
        "convention_mismatch": (c_step is not None and c_step != c),
    }


def calibrate(imu_recs: Dict[int, dict], *,
              log: Optional[Callable] = None) -> dict:
    """用记录下来的单步旋转解安装旋转；返回标定 dict。

    ``imu_recs`` 每项至少含 ``step_rad``、``q_before``、``snap_before``、
    ``snap_after``、``w_quat``。
    """
    note = log or (lambda *_a, **_k: None)
    usable = sorted(i for i, r in imu_recs.items()
                    if r.get("w_quat") is not None
                    and abs(float(r.get("step_rad", 0.0))) > 1e-6)
    if len(usable) < 3:
        return {"ok": False, "error": f"有效步进只有 {len(usable)} 个，至少需要 3 个"}

    votes: Dict[int, float] = {}
    for i in usable:
        rec = imu_recs[i]
        cross = np.cross(rec["snap_before"].accel_g, rec["snap_after"].accel_g)
        c = gravity_convention_sign(rec["w_quat"],
                                    rec["snap_before"].accel_g,
                                    rec["snap_after"].accel_g)
        if c is not None:
            votes[c] = votes.get(c, 0.0) + float(np.linalg.norm(cross))
    if votes:
        convention = 1 if votes.get(1, 0.0) >= votes.get(-1, 0.0) else -1
    else:
        convention = 1
        note("IMU 标定：所有步进都无法用重力判断四元数符号，按默认 +1 处理。",
             "warn")

    # 用第一次「回 q0 停稳」的实测位形算关节轴
    q_ref = np.asarray(imu_recs[usable[0]]["q_before"], float)
    axes_all, R_flange = fk_frames(q_ref)
    axes = np.asarray([axes_all[i] for i in usable], float)
    steps = np.asarray([imu_recs[i]["step_rad"] for i in usable], float)
    w = np.asarray([convention * imu_recs[i]["w_quat"] for i in usable], float)

    m, signs, residual, second, gap = solve_mount(axes, steps, w)
    r_fs = R_flange.T @ m.T

    signs_full = np.zeros(len(axes_all), dtype=int)
    for k, i in enumerate(usable):
        signs_full[i] = int(signs[k])

    per_joint = []
    for i in range(len(axes_all)):
        rec = imu_recs.get(i)
        if rec is None:
            continue
        w_i = convention * rec["w_quat"]
        exp = m @ axes_all[i]
        wn, en = float(np.linalg.norm(w_i)), float(np.linalg.norm(exp))
        if wn < 1e-9 or en < 1e-9:
            continue
        cos = float(np.dot(w_i, exp) / (wn * en))
        per_joint.append({
            "joint": i + 1,
            "step_deg": round(math.degrees(float(rec["step_rad"])), 2),
            "measured_deg": round(math.degrees(wn), 2),
            "ratio": round(wn / abs(float(rec["step_rad"])), 4),
            "axis_err_deg": round(math.degrees(math.acos(
                float(np.clip(abs(cos), 0.0, 1.0)))), 2),
            "sign": int(signs_full[i]),
        })

    return {
        "ok": bool(gap >= MIN_SOLVE_GAP),
        "convention": int(convention),
        "R_flange_sensor": r_fs.tolist(),
        "residual_rad": float(residual),
        "second_best_rad": float(second),
        "gap": float(gap),
        "signs": [int(v) for v in signs_full],
        "per_joint": per_joint,
        "cal_q_deg": [round(math.degrees(float(v)), 3) for v in q_ref],
    }
