# -*- coding: utf-8 -*-
"""方向检查：逐轴动作一步，确认转向与期望一致、其它轴无明显串扰。

步幅由 `config/hardware.yaml` 的 `arm.step_rad` 控制（默认 0.30 rad ≈ 17.2°）；
贴近限位时自动缩短，两边余地不足则跳过该轴。

两种判据：

- **编码器**（始终启用）：单关节步进 δ 后，目标轴实测位移与指令同号且达到
  ``min_travel_ratio``，非目标轴位移不超过 ``crosstalk_tol_deg``。
- **末端 IMU**（``config/hardware.yaml`` 的 ``imu.enabled`` 为 true 时启用）：
  用维特 WT9011DCL 测末端真实旋转矢量，与正运动学算出的关节轴同向。
  编码器只能证明「电机照指令动了」，IMU 才能证明「连杆绕对的轴转」。
  ``imu.enabled`` 为 true 而 IMU 打不开时按配置失败，不会静默退化成编码器判据；
  ``imu.enabled`` 为 false 时结果与日志明确标注「仅编码器判据」。

IMU 安装标定：``imu.cal_file``（默认 ``var/imu_mount.json``）优先，否则用内置
标定。标定必须在弯好的标定姿态上逐轴采样（零位各轴共线，符号解不唯一）。
换夹爪/支架/传感器后，用 ``--set imu_calibrate=true`` 单独跑一次标定：

    python items/arm/040_direction.py --yes --set imu_calibrate=true

安全性：只做小步 movej，速度取 ``arm.speed``；结束后回起始位形，不失能。
"""
import math

ITEM = {
    "id": "arm.direction",
    "title": "方向检查",
    "domain": "arm",
    "order": 40,
    "requires": ["stm32"],
    "description": "逐轴动作一步，检查转向、串扰；可选末端 IMU 验证真实旋转轴。",
    "timeout_s": 900,
    "criteria": {
        "crosstalk_tol_deg": 1.0,
        "settle_s": 0.5,
        "min_travel_ratio": 0.5,
        "imu_axis_tol_deg": 60.0,
        "imu_travel_ratio_min": 0.5,
        "imu_travel_ratio_max": 1.6,
        "imu_calibrate": False,
        "human_verdict": False,
        "max_retries": 2,
        "cal_speed": 0.0,        # 0 = 用 arm.speed
    },
}


def _limits(arm, n):
    """优先读固件软限位；读不到退回协议常量（两者应一致）。"""
    
    q_min = [float(v) for v in FW_QMIN[:n]]
    q_max = [float(v) for v in FW_QMAX[:n]]
    getter = getattr(getattr(arm, "params", None), "get_joint_param", None)
    if not callable(getter):
        return q_min, q_max
    try:
        for i in range(n):
            param = getter(i).value
            q_min[i] = float(param.q_min)
            q_max[i] = float(param.q_max)
    except Exception:                            # noqa: BLE001 —— 旧固件没有 0x24
        pass
    return q_min, q_max


def _q(arm, timeout=0.3):
    from _common import bench_hw as hw

    return hw.q_of(arm, timeout=timeout)


def _wait_settled(ctx, arm, n, *, eps=0.003, frames=4, timeout=5.0):
    """等实测位形稳定；返回最后读到的 q。"""
    prev = _q(arm)
    if len(prev) != n:
        return prev
    stable = 0
    deadline = timeout
    while deadline > 0:
        ctx.sleep(0.05)
        deadline -= 0.05
        cur = _q(arm)
        if len(cur) != n:
            return cur
        if max(abs(a - b) for a, b in zip(cur, prev)) <= eps:
            stable += 1
            if stable >= frames:
                return cur
        else:
            stable = 0
        prev = cur
    return prev


def _ensure_ready(ctx, arm):
    from _common import bench_hw as hw

    state = hw.state_of(arm)
    errs = [int(getattr(j, "err", 0) or 0) for j in (state.joints or [])]
    if state.faulted or any(code >= 2 for code in errs):
        raise RuntimeError(f"整臂有故障：err={errs}，先复位/排查")
    if not state.enabled:
        arm.enable()
        ctx.sleep(0.3)
        state = hw.state_of(arm)
        if not state.enabled:
            raise RuntimeError("使能未生效")
        errs = [int(getattr(j, "err", 0) or 0) for j in (state.joints or [])]
        if any(code >= 2 for code in errs):
            raise RuntimeError(f"使能后仍报故障：err={errs}")
    return state


def _cal_pose(ctx, arm, q_target, speed, limits):
    q_min, q_max = limits
    for i in range(7):
        if not (q_min[i] + 0.1 <= q_target[i] <= q_max[i] - 0.1):
            raise RuntimeError(
                f"J{i + 1} 标定角 {math.degrees(q_target[i]):.1f}° 超出可用行程 "
                f"[{math.degrees(q_min[i]):.1f}, {math.degrees(q_max[i]):.1f}]°")
    now = _q(arm)
    diff = max(abs(a - b) for a, b in zip(now, q_target))
    if diff > 0.02:
        ctx.info("慢速摆到 IMU 标定姿态：" + " ".join(
            f"J{i + 1}={math.degrees(q_target[i]):+.1f}°" for i in range(7)))
        arm.movej(list(q_target), speed=speed)
        _wait_settled(ctx, arm, len(now))
    return now


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过方向检查")
        return ctx.pass_("fake 方向检查")

    from _common import bench_hw as hw
    
    cfg = hw.section("arm")
    step = float(cfg.get("step_rad") or 0.30)
    speed = float(cfg.get("speed") or 0.2)
    settle = float(ctx.criteria("settle_s", 0.5))
    tol = math.radians(float(ctx.criteria("crosstalk_tol_deg", 1.0)))
    min_ratio = float(ctx.criteria("min_travel_ratio", 0.5))
    axis_tol = float(ctx.criteria("imu_axis_tol_deg", 60.0))
    ratio_min = float(ctx.criteria("imu_travel_ratio_min", 0.5))
    ratio_max = float(ctx.criteria("imu_travel_ratio_max", 1.6))
    do_calibrate = bool(ctx.criteria("imu_calibrate", False))
    human = bool(ctx.criteria("human_verdict", False))
    max_retries = int(ctx.criteria("max_retries", 2))
    cal_speed = float(ctx.criteria("cal_speed", 0.0)) or speed
    imu_cfg = hw.section("imu")
    imu_enabled = bool(imu_cfg.get("enabled")) or do_calibrate
    cal_file = str(imu_cfg.get("cal_file") or "var/imu_mount.json")

    reader = None
    mount = None
    if imu_enabled:
        try:
            reader = WitMotionUSB(
                str(imu_cfg.get("port") or ""),
                log=lambda text, level="info": ctx.log(str(text), level),
            ).open()
            reader.read_mode(attempts=2)
            if not do_calibrate:
                mount = load_mount(cal_file, log=ctx.log)
                ctx.info(f"IMU 标定来源：{mount['source']}（gap={mount['gap']:.1f}）")
        except Exception as exc:                 # noqa: BLE001
            if reader is not None:
                reader.close()
            return ctx.fail(f"IMU 不可用：{exc.__class__.__name__}: {exc}；"
                            "如不使用 IMU 请把 imu.enabled 设为 false")
    else:
        ctx.warn("IMU 未启用（config/hardware.yaml 的 imu.enabled=false）："
                 "本项只做编码器判据，传感器朝向不参与判定。")
    imu_used = reader is not None and mount is not None

    try:
        with hw.arm_session(ctx, enable=True) as arm:
            state = _ensure_ready(ctx, arm)
            q_now = list(getattr(state, "q", None) or [])
            n = int(getattr(state, "n", 0) or len(q_now))
            if n != 7 or len(q_now) < n:
                return ctx.fail(f"本项只支持 7 轴整臂（读到 n={n}，"
                                f"q={len(q_now)}）")
            q0 = [float(v) for v in q_now[:n]]
            q_start = list(q0)       # 进入本项时的原始位形，收尾回到这里
            q_base = list(q0)        # 逐轴采样的基准位形；标定时换成标定位姿
            q_min, q_max = _limits(arm, n)

            uid_info = {}
            try:
                info = arm.license(timeout=2.0)
                uid_info = {"uid": str(info.uid_hex),
                            "state": int(info.state),
                            "activated": bool(info.activated)}
                ctx.info(f"板子 UID：{info.uid_hex}（state={info.state}，"
                         f"{'已激活' if info.activated else '未激活'}）")
            except Exception as exc:             # noqa: BLE001 —— UID 只是附加信息
                ctx.warn(f"读取板子 UID 失败：{exc.__class__.__name__}: {exc}")

            cal_target = None
            if do_calibrate:
                raw_cal = imu_cfg.get("cal_q_deg") or DEFAULT_CAL_Q_DEG
                try:
                    if isinstance(raw_cal, (list, tuple)):
                        cal_target = [math.radians(float(v)) for v in raw_cal]
                        if len(cal_target) != 7:
                            raise ValueError(
                                f"标定姿态需要 7 个角度，收到 {len(cal_target)} 个")
                    else:
                        cal_target = parse_cal_q(str(raw_cal))
                except (TypeError, ValueError) as exc:
                    return ctx.fail(str(exc))
                _cal_pose(ctx, arm, cal_target, cal_speed, (q_min, q_max))
                # 标定必须在弯好的标定位姿上逐轴采样。若仍以启动位形（通常
                # 接近零位）为基准，J1/J3/J5 轴接近 Z、J2/J4/J6 轴接近 X，
                # 符号搜索退化，次优/最优残差几乎相同（gap≈1，解不唯一）。
                q_base = [float(v) for v in _q(arm)[:n]]
                ctx.info("标定姿态到位，开始逐轴采样：" + " ".join(
                    f"J{i + 1}={math.degrees(v):+.1f}°"
                    for i, v in enumerate(q_base)))

            rows = []
            imu_recs = {}
            for index in range(n):
                target, delta = plan_step(index, q_base, step, q_min, q_max)
                if abs(float(delta)) < 1e-9:
                    ctx.error(f"J{index + 1} 两边余地都不足 {MIN_STEP_DEG:g}°，"
                              "无法判定")
                    rows.append({"joint": index + 1, "ok": False,
                                 "enc": "已到限位，跳过", "imu": None})
                    continue
                if abs(float(delta)) < step - 1e-6:
                    ctx.warn(f"J{index + 1} 靠近限位，本次只推 "
                             f"{math.degrees(abs(delta)):.1f}°")

                retries = 0
                while True:
                    cur = _q(arm)
                    if (len(cur) != n
                            or max(abs(a - b) for a, b in zip(cur, q_base)) > 0.02):
                        arm.movej(q_base, speed=speed)
                    before = _wait_settled(ctx, arm, n)
                    snap_b = reader.snapshot() if reader is not None else None
                    ctx.info(f"J{index + 1}：推 {math.degrees(delta):+.1f}°")
                    arm.movej(target, speed=speed)
                    after = _wait_settled(ctx, arm, n)
                    snap_a = reader.snapshot() if reader is not None else None
                    if settle > 0:
                        ctx.sleep(settle)
                    after = _q(arm)
                    if len(before) != n or len(after) != n:
                        return ctx.fail(f"J{index + 1} 读不到位形")

                    dq = [after[k] - before[k] for k in range(n)]
                    verdict = classify(index, float(delta), dq,
                                          crosstalk_tol_rad=tol,
                                          min_travel_ratio=min_ratio)
                    imu_v = None
                    if reader is not None and mount is not None:
                        imu_v = imu_verdict(
                            mount, before, float(delta), index, snap_b, snap_a)
                        imu_v["ok"] = bool(
                            imu_v.get("ok")
                            and float(imu_v.get("ratio", 0.0)) >= ratio_min
                            and float(imu_v.get("ratio", 0.0)) <= ratio_max
                            and float(imu_v.get("axis_err_deg", 180.0)) <= axis_tol)
                    elif reader is not None and do_calibrate:
                        rec = imu_recs.setdefault(index, {})
                        rec.update(step_rad=float(delta), q_before=list(before),
                                   snap_before=snap_b, snap_after=snap_a,
                                   w_quat=delta_rotvec(snap_b.quat,
                                                               snap_a.quat))

                    imu_ok = True if imu_v is None else bool(imu_v.get("ok"))
                    ok = verdict.status == STATUS_PASS and imu_ok
                    detail = (f"指令 {verdict.cmd_deg:+.1f}°，实测 "
                              f"{verdict.real_deg:+.1f}°，编码器={verdict.text}")
                    if imu_v is not None:
                        detail += (f"，IMU 转角 {imu_v.get('measured_deg')}°/指令 "
                                   f"{imu_v.get('step_deg')}°，轴偏 "
                                   f"{imu_v.get('axis_err_deg')}°")
                        ctx.log(
                            f"判据 J{index + 1} IMU 轴偏 "
                            f"{imu_v.get('axis_err_deg')}° ≤ {axis_tol:g}° 且转角比 "
                            f"{imu_v.get('ratio')} ∈ [{ratio_min:g}, {ratio_max:g}] → "
                            f"{'PASS' if imu_ok else 'FAIL'}",
                            "info" if imu_ok else "warn")
                    ctx.log(f"判据 J{index + 1} 编码器 {verdict.text}，"
                            f"串扰 {verdict.crosstalk_deg:.3f}° ≤ "
                            f"{math.degrees(tol):.3f}° → "
                            f"{'PASS' if verdict.status == STATUS_PASS else 'FAIL'}",
                            "info" if verdict.status == STATUS_PASS else "warn")
                    ctx.info(f"J{index + 1}：{detail} → "
                             f"{'通过' if ok else '不通过'}")
                    manual = ""
                    if human:
                        choice = ctx.choose(
                            f"J{index + 1} 方向是否正确？",
                            ["通过", "不通过", "重测"], default="通过")
                        if choice == "重测":
                            if retries < max_retries:
                                retries += 1
                                ctx.warn(f"J{index + 1}：重新检测"
                                         f"（第 {retries} 次）")
                                continue
                            ctx.warn(f"J{index + 1}：重测次数已用完，"
                                     "沿用自动判据")
                        else:
                            manual = "通过" if choice == "通过" else "不通过"
                            ok = bool(ok) and manual == "通过"
                    rows.append({"joint": index + 1, "ok": bool(ok),
                                 "enc": verdict.text, "imu": imu_v,
                                 "manual": manual})
                    break

            cal = None
            if do_calibrate:
                cal = calibrate(imu_recs, log=ctx.log)
                if cal.get("ok"):
                    saved = save_mount(
                        cal_file,
                        R_flange_sensor=cal["R_flange_sensor"],
                        convention=cal["convention"],
                        cal_q_deg=cal["cal_q_deg"],
                        residual_rad=cal["residual_rad"],
                        second_best_rad=cal["second_best_rad"],
                        signs=cal["signs"], per_joint=cal["per_joint"],
                        port=getattr(reader, "port", ""))
                    ctx.ok(f"IMU 安装标定 gap={cal['gap']:.1f}，已保存 {saved}")
                    for row in cal.get("per_joint") or []:
                        ctx.info(
                            f"J{row['joint']} 标定：步进 {row['step_deg']:+.1f}°，"
                            f"实测 {row['measured_deg']:.1f}°，"
                            f"比例 {row['ratio']:.3f}，"
                            f"轴偏 {row['axis_err_deg']:.2f}°，"
                            f"方向={'正确' if row['sign'] > 0 else '装反'}")
                    by_joint = {int(r["joint"]): r for r in rows}
                    for row in cal.get("per_joint") or []:
                        joint = int(row["joint"])
                        if row["sign"] < 0 and joint in by_joint:
                            by_joint[joint]["ok"] = False
                            by_joint[joint]["imu"] = {"sign": row["sign"]}
                    ctx.log(f"判据 IMU 标定唯一性 gap={cal.get('gap', 0):.2f} ≥ "
                            f"{MIN_SOLVE_GAP:g} → PASS", "info")
                else:
                    ctx.error(f"IMU 安装标定失败：{cal.get('error') or '解不唯一'}"
                              f"（gap={cal.get('gap', 0):.2f}）")
            # 回到起始位形，便于后续项从已知位形开始
            try:
                arm.movej(q_start, speed=speed)
                _wait_settled(ctx, arm, n)
            except Exception as exc:             # noqa: BLE001
                ctx.warn(f"收尾回起始位形失败：{exc.__class__.__name__}: {exc}")

        failures = [f"J{r['joint']}" for r in rows if not r["ok"]]
        if do_calibrate and not (cal and cal.get("ok")):
            failures.append("IMU 标定")
        data = {"rows": rows, "calibration": cal,
                "uid": uid_info.get("uid", ""),
                "imu_enabled": bool(imu_enabled), "imu_used": bool(imu_used)}
        if imu_used:
            imu_mode = "verdict"
        elif do_calibrate:
            imu_mode = "calibrate"
        else:
            imu_mode = "encoder_only"
        data["imu_mode"] = imu_mode
        if failures:
            return ctx.fail("未通过：" + "、".join(failures), data=data)
        if do_calibrate:
            detail = "全部方向正确（编码器 + IMU 安装标定）"
        elif imu_used:
            detail = "全部方向正确（含 IMU）"
        else:
            detail = "全部方向正确（仅编码器判据，IMU 未启用）"
        return ctx.pass_(detail, data=data)
    finally:
        if reader is not None:
            reader.close()


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))


# ── 本项自带：方向判据与 IMU 驱动（不依赖外部模块）──────────────────────
# -*- coding: utf-8 -*-
"""方向检查的纯判据：单步规划与编码器分类。

从产线脚本 ``04_方向检查.py`` 抽出的无硬件部分，便于单测：

- :func:`plan_step` —— 从基准位形只推一个关节一步；方向优先 +step，
  贴近上限时改推 −step，两边余地都不够（< ``min_step_rad``）则跳过。
- :func:`classify` —— 实测位移 → 结论：装反 > 没动 > 串扰 > 通过。

只用标准库：不装 numpy 时编码器判据仍可用，IMU 才需要 numpy。
固件软限位是**协议常量**（与固件/URDF 同步），不是现场可调参数。
"""

import math
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

RAD2DEG = 180.0 / math.pi
DEG2RAD = math.pi / 180.0

#: 实测位移至少达到指令位移的这个比例，才算「确实动了」。
ENC_MIN_TRAVEL_RATIO = 0.5
#: 一步至少推这么多（度）才值得下结论；两边余地都不够就跳过该关节。
MIN_STEP_DEG = 1.0
MIN_STEP_RAD = MIN_STEP_DEG * DEG2RAD
#: 非目标关节的实测位移超过这个值 → 报「轴序 / 映射可疑」。
CROSSTALK_TOL_DEG = 1.0

#: 固件软限位（rad）。换固件/URDF 限位后必须同步这里。
FW_QMIN = (-2.809547, -1.727547, -2.809547, -3.071547,
           -2.809547, -1.553547, -1.553547)
FW_QMAX = (2.809547, 1.727547, 2.809547, 0.017547,
           2.809547, 1.553547, 1.553547)

STATUS_PASS = "pass"
STATUS_REVERSED = "reversed"
STATUS_NO_MOVE = "no_move"
STATUS_CROSSTALK = "crosstalk"
STATUS_TEXT = {
    STATUS_PASS: "方向正确",
    STATUS_REVERSED: "方向相反（装反）",
    STATUS_NO_MOVE: "几乎没动",
    STATUS_CROSSTALK: "自身正确，但带动了别的关节",
}


@dataclass
class JointVerdict:
    joint: int
    cmd_deg: float
    real_deg: Optional[float]
    status: str
    crosstalk_joint: Optional[int] = None
    crosstalk_deg: float = 0.0

    @property
    def label(self) -> str:
        return f"J{self.joint + 1}"

    @property
    def text(self) -> str:
        return STATUS_TEXT.get(self.status, self.status)


def plan_step(joint: int, q_base: Sequence[float], step_rad: float,
              q_min: Sequence[float], q_max: Sequence[float],
              min_step_rad: float = MIN_STEP_RAD) -> Tuple[List[float], float]:
    """从基准姿态 ``q_base`` 出发只给这一关节推一步；返回 ``(target_q, delta)``。"""
    target = [float(v) for v in q_base]
    step = abs(float(step_rad))
    room_up = float(q_max[joint] - q_base[joint])
    room_dn = float(q_base[joint] - q_min[joint])
    if room_up >= step or (room_up >= room_dn and room_up >= min_step_rad):
        delta = min(step, room_up)
    elif room_dn >= min_step_rad:
        delta = -min(step, room_dn)
    else:
        delta = 0.0
    target[joint] = float(q_base[joint] + delta)
    return target, float(delta)


def classify(joint: int, cmd_delta: float, dq: Sequence[float], *,
             crosstalk_tol_rad: float,
             min_travel_ratio: float = ENC_MIN_TRAVEL_RATIO) -> JointVerdict:
    """给一个关节的实测位移下结论：装反 > 没动 > 串扰 > 通过。"""
    crosstalk_joint = None
    crosstalk = 0.0
    for i, value in enumerate(dq):
        if i == joint:
            continue
        if abs(float(value)) > crosstalk:
            crosstalk = abs(float(value))
            crosstalk_joint = i

    real = float(dq[joint])
    need = abs(cmd_delta) * min_travel_ratio
    if abs(real) < need:
        status = STATUS_NO_MOVE
    elif cmd_delta * real < 0.0:
        status = STATUS_REVERSED
    elif crosstalk > crosstalk_tol_rad:
        status = STATUS_CROSSTALK
    else:
        status = STATUS_PASS
    return JointVerdict(
        joint=joint,
        cmd_deg=cmd_delta * RAD2DEG,
        real_deg=real * RAD2DEG,
        status=status,
        crosstalk_joint=None if status == STATUS_NO_MOVE else crosstalk_joint,
        crosstalk_deg=0.0 if status == STATUS_NO_MOVE else crosstalk * RAD2DEG,
    )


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
- 本机内置 2026-12-03 在台架臂上标定的值；外部
  ``var/imu_mount.json`` 优先。标定不可靠时测试项必须判失败，不能把
  「解不唯一」当成方向正确。

本模块**只依赖 numpy 与 pyserial**，不依赖旧产线上位机仓库。
"""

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

#: 内置标定：2026-12-03 14:02 在台架臂上完成（step 0.30 rad，gap=6.45）。
#: 这是「传感器→法兰」的安装旋转，只随支架/装法变化。
BUILTIN_MOUNT = {
    "source": "builtin",
    "created": "2026-12-03T14:02:14+0800",
    "R_flange_sensor": (
        (0.7325503491473069, 0.6791208577891669, 0.04652791076187121),
        (-0.6748051192887241, 0.7334800079399674, -0.08151766025908078),
        (-0.0894876357151602, 0.028318518112541404, 0.9955852673608725),
    ),
    "convention": 1,
    "cal_q_deg": [-0.011, 15.128, 15.005, -15.048, 15.005, 9.934, 15.005],
    "gap": 6.453035701353616,
    "residual_rad": 0.013101401016905025,
    "second_best_rad": 0.0845438084998387,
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
