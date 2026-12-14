# -*- coding: utf-8 -*-
"""方向检查。

两种工作模式，由 `config/hardware.yaml` 的 `dxl` 段决定：

- **DXL360S 全关节检测**（`dxl.port` 或 `dxl.bluetooth` 非空）：用倾角仪测
  「差值符号对」，流程为 J7(GYRO) → J6/J4/J2(X/Y) → J6 门禁 →
  J5/J3/J1(GYRO + J6 setup +85°)。判定：
  Δ+ = 0位 - +limit，Δ- = 回0位 - -limit，pair = (sign(Δ+), sign(Δ-))；
  正常关节两个符号都要匹配期望对，J4 的 +limit 被固件夹住只看 Δ-。
  期望表可用判据 `expected` 覆盖（现场更换安装方向后按实测重定）。
- **编码器 / 末端 IMU**（`dxl` 留空时）：逐轴动作一步，确认转向与期望一致、
  其它轴无明显串扰。步幅由 `arm.step_rad` 控制（默认 0.30 rad ≈ 17.2°）；
  编码器证明「电机照指令动了」，IMU 证明「连杆绕对的轴转」。
  IMU 安装标定见 `imu.cal_file` / `--set imu_calibrate=true`。

安全性：DXL 模式会让每个关节走到 ±`span_deg` 的限位附近（默认 60°），
以 `arm.speed` 运动，结束后回 0 位、不失能；编码器模式只做小步 movej，
结束后回起始位形。
"""
import math

ITEM = {
    "id": "arm.direction",
    "title": "方向检查",
    "domain": "arm",
    "order": 40,
    "requires": ["stm32"],
    "description": "DXL 全关节差值符号对检测；未接 DXL 时退回逐轴编码器/IMU 检查。",
    "timeout_s": 1800,
    "criteria": {
        "crosstalk_tol_deg": 5.0,
        "settle_s": 0.5,
        "min_travel_ratio": 0.5,
        "imu_axis_tol_deg": 60.0,
        "imu_travel_ratio_min": 0.5,
        "imu_travel_ratio_max": 1.6,
        "imu_calibrate": False,
        "human_verdict": False,
        "max_retries": 2,
        "cal_speed": 0.0,        # 0 = 用 arm.speed
        # —— DXL360S 全关节检测（config/hardware.yaml 的 dxl 有端口时启用）——
        "speed": 0.0,            # 0 = 用 arm.speed
        "span_deg": 60.0,        # 每个关节向两侧各走多少度
        "margin_deg": 1.0,       # 离固件软限位留的余量
        "setup_j6_deg": 85.0,    # J5/J3/J1 检测前 J6 的 setup 角
        "move_timeout_s": 120.0,
        "settle_delay": 0.35,
        "window": 1.2,           # X/Y 连续采样窗口（秒）
        "gyro_samples": 5,       # 每个位姿的 GYRO 查询次数
        "gyro_poll_hz": 8.0,     # 运动期间 GYRO 轮询频率
        "gyro_window": 2.0,      # 位姿稳定后额外等待 / GYRO 取值窗口
        "closure_tol_deg": 3.0,  # 回零闭合差上限
        "xy_min_change": 2.0,
        "gyro_min_change": 1.0,
        "xy_noise": 5.0,         # 静止窗口峰峰上限（°）
        "gyro_noise": 5.0,
        "gyro_noise_ratio": 0.0, # 0 = 用固定 gyro_noise
        "expected": "1:-+,2:-+,3:-+,4:-,5:-+,6:+-,7:+-",
        "dxl_timeout_s": 3.0,    # 单次 DXL 查询超时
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

    dxl_cfg = hw.section("dxl")
    if _dxl_enabled(dxl_cfg):
        return _run_dxl(ctx, dxl_cfg)

    cfg = hw.section("arm")
    step = float(cfg.get("step_rad") or 0.30)
    speed = float(cfg.get("speed") or 0.2)
    settle = float(ctx.criteria("settle_s", 0.5))
    tol = math.radians(float(ctx.criteria("crosstalk_tol_deg", 5.0)))
    min_ratio = float(ctx.criteria("min_travel_ratio", 0.5))
    axis_tol = float(ctx.criteria("imu_axis_tol_deg", 60.0))
    ratio_min = float(ctx.criteria("imu_travel_ratio_min", 0.5))
    ratio_max = float(ctx.criteria("imu_travel_ratio_max", 1.6))
    calibrate = bool(ctx.criteria("imu_calibrate", False))
    human = bool(ctx.criteria("human_verdict", False))
    max_retries = int(ctx.criteria("max_retries", 2))
    cal_speed = float(ctx.criteria("cal_speed", 0.0)) or speed
    imu_cfg = hw.section("imu")
    use_imu = bool(imu_cfg.get("enabled")) or calibrate
    cal_file = str(imu_cfg.get("cal_file") or "var/imu_mount.json")

    reader = None
    mount = None
    if use_imu:
        try:
            reader = WitMotionUSB(
                str(imu_cfg.get("port") or ""),
                log=lambda text, level="info": ctx.log(str(text), level),
            ).open()
            reader.read_mode(attempts=2)
            if not calibrate:
                mount = load_mount(cal_file, log=ctx.log)
                ctx.info(f"IMU 标定来源：{mount['source']}（gap={mount['gap']:.1f}）")
        except Exception as exc:                 # noqa: BLE001
            if reader is not None:
                reader.close()
            return ctx.fail(f"IMU 不可用：{exc.__class__.__name__}: {exc}；"
                            "如不使用 IMU 请把 imu.enabled 设为 false")

    try:
        with hw.arm_session(ctx, enable=True) as arm:
            hw.ensure_inside_limits(ctx, arm)
            state = _ensure_ready(ctx, arm)
            q_now = list(getattr(state, "q", None) or [])
            n = int(getattr(state, "n", 0) or len(q_now))
            if n != 7 or len(q_now) < n:
                return ctx.fail(f"本项只支持 7 轴整臂（读到 n={n}，"
                                f"q={len(q_now)}）")
            q0 = [float(v) for v in q_now[:n]]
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
            if calibrate:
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
                ctx.info("标定姿态到位，开始逐轴采样")

            rows = []
            imu_recs = {}
            for index in range(n):
                target, delta = plan_step(index, q0, step, q_min, q_max)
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
                            or max(abs(a - b) for a, b in zip(cur, q0)) > 0.02):
                        hw.move_near(ctx, arm, q0, speed=speed, tol=0.06)
                    before = _wait_settled(ctx, arm, n)
                    snap_b = reader.snapshot() if reader is not None else None
                    ctx.info(f"J{index + 1}：推 {math.degrees(delta):+.1f}°")
                    try:
                        arm.movej(target, speed=speed)
                    except Exception as exc:         # noqa: BLE001
                        # 本臂在部分位姿有 3~4° 的静态保持误差，SDK 的
                        # movej 到位判据（0.03 rad）会超时；只要实测确实
                        # 走过了判据所需的最小行程，就按实测位形继续判定，
                        # 不把「控制静差」误报成「方向检查失败」。
                        if type(exc).__name__ != "MotionTimeoutError":
                            raise
                        cur_after = _q(arm)
                        moved = max(
                            (abs(a - b) for a, b in zip(cur_after, before)),
                            default=0.0)
                        if moved < 0.5 * abs(float(delta)):
                            raise
                        ctx.warn(
                            f"J{index + 1} movej 未到位（{exc}），实测已移动 "
                            f"{math.degrees(moved):.1f}°；按实测位形判定")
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
                    elif reader is not None and calibrate:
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
            if calibrate:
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
                hw.move_near(ctx, arm, q0, speed=speed, tol=0.06)
                _wait_settled(ctx, arm, n)
            except Exception as exc:             # noqa: BLE001
                ctx.warn(f"收尾回 q0 失败：{exc.__class__.__name__}: {exc}")

        failures = [f"J{r['joint']}" for r in rows if not r["ok"]]
        if calibrate and not (cal and cal.get("ok")):
            failures.append("IMU 标定")
        data = {"rows": rows, "calibration": cal, "uid": uid_info.get("uid", "")}
        if failures:
            return ctx.fail("未通过：" + "、".join(failures), data=data)
        detail = "全部方向正确" + ("（含 IMU）" if use_imu else "（编码器）")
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
- 安装旋转 ``R_flange_sensor`` 只随**支架/装法**变化；换夹具、换支架或换
  传感器时必须重新标定（见 :func:`calibrate` / :func:`save_mount`）。
- 本机内置 2026-12-02 在 ``Litearm1.14.2-7J`` 上标定的值；外部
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


# ═════════════════════════════════════════════════════════════════════════════
#  DXL360S 全关节方向检测（差值符号对）
# ═════════════════════════════════════════════════════════════════════════════
# 判定：
#   Δ+ = 0位 - +limit，Δ- = 回0位 - -limit，pair = (sign(Δ+), sign(Δ-))
#   正常关节两个符号都要匹配期望对；J4 的 +limit 被固件夹住，只看 Δ-。
# 流程：J7(GYRO) → J6/J4/J2(X/Y) → J6 门禁 → J5/J3/J1(GYRO + J6 setup)。
# 只有 config/hardware.yaml 的 dxl.port / dxl.bluetooth 非空时才走这条路径；
# 两者都留空时 run() 仍用上面的编码器/IMU 判据。
#
# 依赖：pyserial（串口/蓝牙 SPP）、litearm（由 bench_hw 打开会话）。
# 蓝牙 RFCOMM 需要解释器支持 socket.AF_BLUETOOTH；不支持时请用 dxl.port
# 指向系统绑定的 /dev/rfcommX 或 USB 串口。

import errno
import re
import select
import socket
import threading
from contextlib import contextmanager
from pathlib import Path
from statistics import median

#: 默认期望符号对（当前基准安装）。现场换安装方向后用判据 expected 覆盖。
DEFAULT_DXL_EXPECTED = "1:-+,2:-+,3:-+,4:-,5:-+,6:+-,7:+-"

_ANGLE_RE = re.compile(
    r"(X-Y|[XY]|GYRO(?:_[A-Z0-9]+)?)\s*:\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*DEG",
    re.I,
)
_DXL_TRAD_RE = re.compile(rb"X\s*([+-]\d+)\s*Y\s*([+-]\d+)")


class DxlError(RuntimeError):
    """DXL360S 打不开、无应答或数据无效。"""


def _dxl_enabled(cfg) -> bool:
    return bool(str((cfg or {}).get("port") or "").strip()
                or str((cfg or {}).get("bluetooth") or "").strip())


class _BluetoothSerial:
    """把 RFCOMM socket 包成 pyserial 风格的最小接口。"""

    def __init__(self, connection):
        self.connection = connection

    def read(self, size):
        try:
            data = self.connection.recv(size)
        except socket.timeout:
            return b""
        if not data:
            raise OSError("蓝牙串口已断开")
        return data

    def write(self, data):
        self.connection.sendall(data)

    def reset_input_buffer(self):
        # 仪器若还停在连续发送模式，这里必须有时间上限。
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            if not select.select([self.connection], [], [], 0)[0]:
                break
            self.read(1024)


@contextmanager
def _dxl_open_bluetooth(address, channel, timeout):
    if not hasattr(socket, "BTPROTO_RFCOMM"):
        raise DxlError(
            "当前 Python 不支持 RFCOMM（socket.AF_BLUETOOTH）。"
            "发布版需用带蓝牙支持的 Python 构建；现场可改用 dxl.port "
            "指向系统绑定的 /dev/rfcommX 或 USB 串口")
    deadline = time.monotonic() + timeout
    while True:
        with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM,
                           socket.BTPROTO_RFCOMM) as connection:
            connection.settimeout(max(0.1, deadline - time.monotonic()))
            try:
                connection.connect((address, channel))
            except OSError as exc:
                if exc.errno != errno.EBUSY or time.monotonic() >= deadline:
                    raise
            else:
                connection.settimeout(0.1)
                yield _BluetoothSerial(connection)
                return
        # BlueZ 可能仍在释放上一次 RFCOMM 会话。
        time.sleep(0.25)


@contextmanager
def _dxl_session(ctx, cfg):
    """打开 DXL360S，yield `(port, timeout)`。"""
    try:
        import serial
    except ModuleNotFoundError as exc:
        raise DxlError("需要 pyserial：python3 -m pip install pyserial") from exc
    timeout = float(cfg.get("timeout_s") or 3.0)
    name = str(cfg.get("port") or "").strip()
    if name:
        port = serial.Serial(name, baudrate=9600, timeout=0.1,
                             write_timeout=timeout)
        ctx.info(f"DXL360S：串口 {name}")
        try:
            yield port, timeout
        finally:
            try:
                port.close()
            except Exception:                    # noqa: BLE001
                pass
        return
    address = str(cfg.get("bluetooth") or "").strip()
    channel = int(cfg.get("channel") or 1)
    with _dxl_open_bluetooth(address, channel, max(timeout, 8.0)) as port:
        ctx.info(f"DXL360S：蓝牙 {address} 通道 {channel}")
        yield port, timeout


def _dxl_parse_angles(line: str, *, gyro: bool = False):
    fields = [_ANGLE_RE.fullmatch(field.strip()) for field in line.split(",")]
    if len(fields) <= 2 and all(fields):
        angles = {field[1].upper(): float(field[2]) for field in fields}
        if len(angles) == len(fields) and \
                all(axis.startswith("GYRO") == gyro for axis in angles):
            return angles
    return {}


def _dxl_parse_ack(line: str) -> bool:
    return line == "OK"


def _dxl_read_reply(port, timeout: float, parse):
    deadline = time.monotonic() + timeout
    frame = bytearray()
    last_line = ""
    while time.monotonic() < deadline:
        char = port.read(1)
        if char in (b"\r", b"\n"):
            if frame:
                last_line = frame.decode("ascii", errors="replace").strip()
                value = parse(last_line)
                if value:
                    return value, last_line
                frame.clear()
        elif char:
            if len(frame) < 256:
                frame.extend(char)
    return None, last_line


def _dxl_query(port, command: bytes, timeout: float, parse):
    port.reset_input_buffer()
    port.write(command + b"\r\n")
    reply = _dxl_read_reply(port, timeout, parse)
    # 仪器可能丢掉紧跟在上一答后的命令。
    time.sleep(0.15)
    return reply


class _DxlTradReader:
    """解析 DNSP（INIT:CONT ON TRAD）数值流：X±ddddY±dddd，无换行。"""

    def __init__(self, port, timeout: float = 1.0):
        self.port = port
        self.timeout = float(timeout)
        self.buf = bytearray()

    def read_sample(self, should_stop=None):
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            if should_stop and should_stop():
                return None
            match = _DXL_TRAD_RE.search(self.buf)
            if match:
                x = int(match.group(1)) / 100.0
                y = int(match.group(2)) / 100.0
                raw = bytes(match.group(0)).decode("ascii", errors="replace")
                del self.buf[:match.end()]
                return {"X": x, "Y": y, "raw": raw}
            chunk = self.port.read(256)
            if chunk:
                self.buf.extend(chunk)
                if len(self.buf) > 8192:
                    del self.buf[:-2048]
        return None


def _dxl_gyro_read(port, timeout: float = 3.0):
    """DCMP 下查一次陀螺仪；返回 {'axis','value','raw'} 或 None。"""
    values, received = _dxl_query(
        port, b"MEAS:GYRODEG?", timeout,
        lambda line: _dxl_parse_angles(line, gyro=True))
    if not values:
        return None
    axis, value = next(iter(values.items()))
    return {"axis": str(axis), "value": float(value), "raw": received}


def _dxl_median(values):
    return float(median(values)) if values else None


def _dxl_spread(values):
    return (max(values) - min(values)) if values else None


def _dxl_shortest(a: float, b: float) -> float:
    """把角度差折到 [-180, 180)。"""
    return (float(b) - float(a) + 180.0) % 360.0 - 180.0


def _dxl_q(arm, *, cached: bool = False) -> list:
    st = arm.get_state(refresh=not cached).value
    return list(st.q) if st is not None else []


def _dxl_settle(ctx, arm, n: int, *, timeout: float = 3.0, eps: float = 0.003,
                frames: int = 4) -> list:
    """等整臂帧间变化 ≤ eps 连续 frames 帧，返回最后一次 q。"""
    try:
        q = _dxl_q(arm)
    except Exception:                            # noqa: BLE001
        return []
    if len(q) != n:
        return q
    stable = 0
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        ctx.sleep(0.05)
        try:
            cur = _dxl_q(arm)
        except Exception:                        # noqa: BLE001
            return q
        if len(cur) != n:
            return cur
        if max(abs(a - b) for a, b in zip(cur, q)) <= eps:
            stable += 1
            if stable >= frames:
                return cur
        else:
            stable = 0
        q = cur
    return q


class _DxlGyroPoller:
    """运动期间持续查询 MEAS:GYRODEG?（必须全程停在 DCMP 陀螺仪模式）。"""

    def __init__(self, port, hz: float = 8.0):
        self.port = port
        self.period = 1.0 / max(1.0, float(hz))
        self.samples: list[tuple[float, float]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.error = ""

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name="dxl-gyro-poller", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                sample = _dxl_gyro_read(self.port, 1.5)
                if sample:
                    with self._lock:
                        self.samples.append(
                            (time.monotonic(), float(sample["value"])))
                self._stop.wait(self.period)
        except Exception as exc:                 # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"

    def window(self, seconds: float = 1.0) -> list[float]:
        cutoff = time.monotonic() - float(seconds)
        with self._lock:
            return [v for t, v in self.samples if t >= cutoff]

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
        if self._thread is not None and self._thread.is_alive():
            self.error = "陀螺仪轮询线程未退出"


def _dxl_wait_gyro_pose(ctx, poller, window: float,
                        timeout: float = 6.0):
    """等轮询器攒够窗口样本；蓝牙陀螺仪首帧可能要 1.5 s。"""
    deadline = time.monotonic() + max(0.5, float(timeout))
    while time.monotonic() < deadline:
        values = poller.window(window)
        if values:
            return {
                "GYRO": _dxl_median(values),
                "spread": {"GYRO": _dxl_spread(values)},
                "n": {"GYRO": len(values)},
            }
        ctx.sleep(0.2)
    return None


def _dxl_acquire(ctx, port, opt) -> dict | None:
    """在一个稳定位姿采集：GYRO_B 多次查询 + X/Y 连续窗口。"""
    timeout = float(opt.timeout)
    try:
        port.write(b"INIT:CONT OFF\r\n")
        time.sleep(0.1)
        gyros = []
        gyro_raw = []
        for _ in range(max(1, int(opt.gyro_samples))):
            sample = _dxl_gyro_read(port, timeout)
            if sample:
                gyros.append(float(sample["value"]))
                gyro_raw.append(sample["raw"])
            time.sleep(0.05)

        ok, _ = _dxl_query(port, b"INIT:CONT ON TRAD", timeout,
                           _dxl_parse_ack)
        if not ok:
            # 从 GYRO 模式切回 DNSP 时，蓝牙偶尔会丢第一次 ACK。
            time.sleep(0.4)
            port.write(b"INIT:CONT OFF\r\n")
            time.sleep(0.2)
            ok, _ = _dxl_query(port, b"INIT:CONT ON TRAD", timeout,
                               _dxl_parse_ack)
        if not ok:
            raise DxlError("无法恢复 DNSP X/Y 数值流")

        reader = _DxlTradReader(port, timeout=0.8)
        xs, ys = [], []
        end = time.monotonic() + float(opt.window)
        while time.monotonic() < end:
            ctx.check_abort()
            sample = reader.read_sample(should_stop=lambda: False)
            if sample:
                xs.append(float(sample["X"]))
                ys.append(float(sample["Y"]))
        port.write(b"INIT:CONT OFF\r\n")
        time.sleep(0.08)
    except Exception as exc:                     # noqa: BLE001
        ctx.warn(f"DXL 采集失败：{exc}")
        return None

    if not xs or not ys or not gyros:
        ctx.warn(f"DXL 样本不足：X={len(xs)} Y={len(ys)} GYRO={len(gyros)}")
        return None
    return {
        "X": _dxl_median(xs),
        "Y": _dxl_median(ys),
        "GYRO": _dxl_median(gyros),
        "spread": {
            "X": _dxl_spread(xs),
            "Y": _dxl_spread(ys),
            "GYRO": _dxl_spread(gyros),
        },
        "n": {"X": len(xs), "Y": len(ys), "GYRO": len(gyros)},
        "samples": {"X": xs, "Y": ys, "GYRO": gyros},
        "gyro_raw": gyro_raw,
    }


def _dxl_limits(q0: float, idx: int, span: float, margin: float,
                fw_min, fw_max) -> tuple[float, float]:
    plus = min(q0 + span, float(fw_max[idx]) - margin)
    minus = max(q0 - span, float(fw_min[idx]) + margin)
    if plus <= minus:
        raise RuntimeError(f"J{idx + 1} 限位夹紧后区间无效")
    return plus, minus


def _dxl_sign(value: float) -> str:
    if value > 1e-9:
        return "+"
    if value < -1e-9:
        return "-"
    return "0"


def _dxl_judge(zero, plus, ret, minus, ret2, axis, *,
               min_change: float, noise: float, closure_tol: float,
               noise_ratio: float = 0.0) -> dict:
    def spread(p):
        value = (p.get("spread") or {}).get(axis)
        return float(value) if value is not None else 0.0

    d_plus = _dxl_shortest(plus[axis], zero[axis])
    d_minus = _dxl_shortest(minus[axis], ret[axis])
    limit_diff = float(plus[axis]) - float(minus[axis])
    magnitude = abs(limit_diff)
    noise_limit = max(float(noise), float(noise_ratio) * magnitude)
    closure_plus = _dxl_shortest(zero[axis], ret[axis])
    closure_minus = _dxl_shortest(ret[axis], ret2[axis])
    closure_total = _dxl_shortest(zero[axis], ret2[axis])
    max_closure = max(abs(closure_plus), abs(closure_minus))
    closure_ok = max_closure <= closure_tol
    quality_ok = all(spread(p) <= noise_limit
                     for p in (zero, plus, ret, minus, ret2))
    sign_plus = _dxl_sign(d_plus)
    sign_minus = _dxl_sign(d_minus)
    pair = (sign_plus, sign_minus)
    same_sign = (sign_plus == sign_minus and sign_plus != "0")

    if magnitude < min_change:
        verdict = "insufficient"
    elif not quality_ok:
        verdict = "noisy"
    elif not closure_ok:
        verdict = "drift"
    else:
        verdict = "clear"

    return {
        "axis": axis,
        "d_plus": round(d_plus, 3),
        "d_minus": round(d_minus, 3),
        "sign_plus": sign_plus,
        "sign_minus": sign_minus,
        "pair": pair,
        "pair_text": f"({sign_plus},{sign_minus})",
        "same_sign": bool(same_sign),
        "limit_diff": round(limit_diff, 3),
        "magnitude": round(magnitude, 3),
        "noise_limit": round(noise_limit, 3),
        "direction": f"{sign_plus}/{sign_minus}",
        "closures": {
            "after_plus": round(closure_plus, 3),
            "after_minus": round(closure_minus, 3),
            "total": round(closure_total, 3),
            "tol": closure_tol,
            "ok": bool(closure_ok),
        },
        "quality_ok": bool(quality_ok),
        "verdict": verdict,
        "trend": (
            f"{axis}: pair=({sign_plus},{sign_minus}) "
            f"d+={d_plus:+.2f}, d-={d_minus:+.2f}, "
            f"limit_diff={limit_diff:+.2f}"),
    }


def _dxl_parse_expected(text: str) -> dict:
    out = {}
    for part in str(text or "").split(","):
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            key, value = part.split(":", 1)
        elif "=" in part:
            key, value = part.split("=", 1)
        else:
            continue
        key = key.strip().lstrip("Jj")
        value = value.strip()
        if not key.isdigit():
            continue
        if value in ("+", "-"):
            out[int(key)] = value
        elif len(value) == 2 and value[0] in "+-" and value[1] in "+-":
            out[int(key)] = (value[0], value[1])
    return out


def _dxl_annotate(res: dict, expected_map: dict) -> dict:
    joint = res.get("joint")
    pair = res.get("pair")
    if joint == 4:
        exp = expected_map.get(4, "-")
        if not isinstance(exp, str):
            exp = "-"
        res["expected"] = exp
        res["expected_text"] = f"Δ-={exp} (only)"
        res["match"] = (res.get("sign_minus") == exp)
        res["same_sign"] = False
    else:
        exp = expected_map.get(joint)
        res["expected"] = exp
        if isinstance(exp, (tuple, list)) and len(exp) == 2:
            res["expected_text"] = f"({exp[0]},{exp[1]})"
            res["match"] = (pair == tuple(exp))
        else:
            res["expected_text"] = "?"
            res["match"] = False

    if res.get("same_sign"):
        res["verdict"] = "same_sign"
    elif not res.get("match"):
        res["verdict"] = "reversed"
    return res


def _dxl_cycle(ctx, arm, base_q, idx, plus_v, minus_v, n, opt,
               speed, pose_fn, extra_wait: float = 0.0):
    def go(target):
        arm.movej([float(v) for v in target], speed=float(speed))
        _dxl_settle(ctx, arm, n)
        ctx.sleep(max(0.0, opt.settle_delay, extra_wait))
        return pose_fn()

    target_plus = list(base_q)
    target_plus[idx] = plus_v
    target_minus = list(base_q)
    target_minus[idx] = minus_v

    base = go(base_q)
    plus = go(target_plus)
    ret = go(base_q)
    minus = go(target_minus)
    ret2 = go(base_q)
    return base, plus, ret, minus, ret2


def _dxl_run_xy(ctx, port, arm, joint, home_q, n, opt, speed,
                fw_min, fw_max) -> dict:
    idx = joint - 1
    plus_v, minus_v = _dxl_limits(
        home_q[idx], idx, math.radians(opt.span_deg),
        math.radians(opt.margin_deg), fw_min, fw_max)

    def pose():
        for _attempt in range(3):
            p = _dxl_acquire(ctx, port, opt)
            if p is not None:
                return p
            ctx.sleep(0.5)
        raise DxlError(f"J{joint} X/Y 采集失败（连续 3 次）")

    zero, plus, ret, minus, ret2 = _dxl_cycle(
        ctx, arm, home_q, idx, plus_v, minus_v, n, opt, speed, pose)
    sep = {a: abs(float(plus[a]) - float(minus[a])) for a in ("X", "Y")}
    axis = max(sep, key=sep.get)
    res = _dxl_judge(zero, plus, ret, minus, ret2, axis,
                     min_change=opt.xy_min_change, noise=opt.xy_noise,
                     closure_tol=opt.closure_tol_deg)
    res.update({
        "joint": joint,
        "method": "XY",
        "plus_limit_rad": round(plus_v, 6),
        "minus_limit_rad": round(minus_v, 6),
        "poses": {
            "base": zero, "plus": plus, "return_plus": ret,
            "minus": minus, "return_minus": ret2,
        },
        "axis_sep": {a: round(v, 3) for a, v in sep.items()},
    })
    return res


def _dxl_run_gyro(ctx, arm, joint, base_q, n, opt, speed, poller,
                  fw_min, fw_max) -> dict:
    idx = joint - 1
    plus_v, minus_v = _dxl_limits(
        base_q[idx], idx, math.radians(opt.span_deg),
        math.radians(opt.margin_deg), fw_min, fw_max)

    def pose():
        p = _dxl_wait_gyro_pose(ctx, poller, opt.gyro_window)
        if p is None:
            raise DxlError(f"J{joint} GYRO 采集失败")
        return p

    zero, plus, ret, minus, ret2 = _dxl_cycle(
        ctx, arm, base_q, idx, plus_v, minus_v, n, opt, speed, pose,
        extra_wait=opt.gyro_window)
    res = _dxl_judge(zero, plus, ret, minus, ret2, "GYRO",
                     min_change=opt.gyro_min_change, noise=opt.gyro_noise,
                     closure_tol=opt.closure_tol_deg,
                     noise_ratio=opt.gyro_noise_ratio)
    res.update({
        "joint": joint,
        "method": "GYRO",
        "plus_limit_rad": round(plus_v, 6),
        "minus_limit_rad": round(minus_v, 6),
        "poses": {
            "base": zero, "plus": plus, "return_plus": ret,
            "minus": minus, "return_minus": ret2,
        },
    })
    return res


def _dxl_enter_gyro(port, timeout: float) -> None:
    port.write(b"INIT:CONT OFF\r\n")
    time.sleep(0.1)
    values, _ = _dxl_query(
        port, b"MEAS:GYRODEG?", timeout,
        lambda line: _dxl_parse_angles(line, gyro=True))
    if not values:
        raise DxlError("DXL360S 无法进入陀螺仪模式")
    port.write(b"CAL:GYRO:ZERO\r\n")
    time.sleep(0.2)


class _DxlOpts:
    """一次 DXL 检测的采样参数（来自判据）。"""

    def __init__(self, ctx):
        self.timeout = float(ctx.criteria("dxl_timeout_s", 3.0))
        self.span_deg = float(ctx.criteria("span_deg", 60.0))
        self.margin_deg = float(ctx.criteria("margin_deg", 1.0))
        self.setup_j6_deg = float(ctx.criteria("setup_j6_deg", 85.0))
        self.move_timeout_s = float(ctx.criteria("move_timeout_s", 120.0))
        self.settle_delay = float(ctx.criteria("settle_delay", 0.35))
        self.window = float(ctx.criteria("window", 1.2))
        self.gyro_samples = int(ctx.criteria("gyro_samples", 5))
        self.gyro_poll_hz = float(ctx.criteria("gyro_poll_hz", 8.0))
        self.gyro_window = float(ctx.criteria("gyro_window", 2.0))
        self.closure_tol_deg = float(ctx.criteria("closure_tol_deg", 3.0))
        self.xy_min_change = float(ctx.criteria("xy_min_change", 2.0))
        self.gyro_min_change = float(ctx.criteria("gyro_min_change", 1.0))
        self.xy_noise = float(ctx.criteria("xy_noise", 5.0))
        self.gyro_noise = float(ctx.criteria("gyro_noise", 5.0))
        self.gyro_noise_ratio = float(ctx.criteria("gyro_noise_ratio", 0.0))
        self.expected = str(ctx.criteria("expected", DEFAULT_DXL_EXPECTED))


def _dxl_save_report(ctx, payload: dict) -> str:
    if not getattr(ctx, "run_dir", None):
        return ""
    path = Path(ctx.run_dir) / (
        "direction_dxl_" + time.strftime("%Y%m%d_%H%M%S") + ".json")
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        return str(path)
    except OSError as exc:
        ctx.warn(f"方向报告写入失败：{exc}")
        return ""


def _run_dxl(ctx, dxl_cfg):
    """DXL360S 全关节方向检测（差值符号对）。"""
    from _common import bench_hw as hw

    arm_cfg = hw.section("arm")
    opt = _DxlOpts(ctx)
    speed = float(ctx.criteria("speed", 0.0) or 0.0) or \
        float(arm_cfg.get("speed") or 0.2)
    expected_map = _dxl_parse_expected(opt.expected)
    j6_idx = 5

    ctx.info(f"DXL 模式：行程 ±{opt.span_deg:g}°，J6 setup "
             f"{opt.setup_j6_deg:+g}°，速度 {speed:g}")
    ctx.info("期望符号对：" + " ".join(
        f"J{k}{_dxl_exp_text(v)}" for k, v in sorted(expected_map.items())))

    with _dxl_session(ctx, dxl_cfg) as (port, dxl_timeout):
        opt.timeout = dxl_timeout
        port.write(b"INIT:CONT OFF\r\n")
        time.sleep(0.2)
        hold, _ = _dxl_query(
            port, b"MEAS:HOLD?", dxl_timeout,
            lambda line: (line if str(line).strip().upper()
                          in {"ON", "OFF"} else None))
        if str(hold or "").strip().upper() == "ON":
            return ctx.fail("DXL HOLD=ON，读数被冻结；请先在仪器上解除 HOLD")

        with hw.arm_session(ctx, enable=True) as arm:
            hw.ensure_inside_limits(ctx, arm)
            state = _ensure_ready(ctx, arm)
            n = int(getattr(state, "n", 0) or 0)
            if n != 7:
                return ctx.fail(f"本项只支持 7 轴整臂（读到 n={n}）")
            arm.move_timeout = opt.move_timeout_s
            # J6 在 ~85° setup 下受重力有 2~3° 静差；SDK 默认 q_tol
            # (0.03 rad≈1.7°) 会让「保持 J6」永远判不到位。方向只看 DXL
            # 读数，q 仅用于记录，放宽到 6° 不影响判据。
            arm.q_tol = max(float(getattr(arm, "q_tol", 0.03)),
                            math.radians(6.0))
            ctx.info(f"到位容差 q_tol={math.degrees(arm.q_tol):.1f}°"
                     "（J6 重力静差补偿）")
            fw_min, fw_max = _limits(arm, n)

            arm.home(timeout=opt.move_timeout_s)
            home_q = [float(v) for v in _dxl_q(arm)]
            if len(home_q) != n:
                return ctx.fail(f"回零后读不到位形（{len(home_q)}/{n}）")
            _dxl_settle(ctx, arm, n)
            ctx.sleep(max(0.0, opt.settle_delay))

            results: list[dict] = []
            setup_q = None
            setup_gate_ok = True
            gyro_joints = [7]
            xy_joints = [6, 4, 2]
            setup_joints = [5, 3, 1]
            total = 7
            step = 0
            poller = None

            try:
                # 1) J7：GYRO，不做 J6 setup
                _dxl_enter_gyro(port, opt.timeout)
                poller = _DxlGyroPoller(port, hz=opt.gyro_poll_hz)
                poller.start()
                try:
                    for joint in gyro_joints:
                        step += 1
                        ctx.progress(step / total, f"J{joint} GYRO")
                        ctx.info(f"[{step}/{total}] J{joint} GYRO（无 J6 setup）"
                                 "：0位 -> +limit -> 回0位 -> -limit -> 回0位")
                        ctx.sleep(0.5)
                        res = _dxl_annotate(_dxl_run_gyro(
                            ctx, arm, joint, home_q, n, opt, speed, poller,
                            fw_min, fw_max), expected_map)
                        results.append(res)
                        _dxl_log_result(ctx, res)
                finally:
                    poller.stop()
                    poller = None

                # 2) J6/J4/J2：X/Y（水平轴）
                for joint in xy_joints:
                    step += 1
                    ctx.progress(step / total, f"J{joint} X/Y")
                    ctx.info(f"[{step}/{total}] J{joint} X/Y（水平轴）"
                             "：0位 -> +limit -> 回0位 -> -limit -> 回0位")
                    ctx.sleep(0.5)
                    res = _dxl_annotate(_dxl_run_xy(
                        ctx, port, arm, joint, home_q, n, opt, speed,
                        fw_min, fw_max), expected_map)
                    results.append(res)
                    _dxl_log_result(ctx, res)

                # J1/J3/J5 依赖 J6 +85° 的 setup：J6 没通过就禁止继续。
                j6_res = next((r for r in results if r.get("joint") == 6),
                              None)
                if j6_res is None:
                    setup_gate_ok = False
                    ctx.error("本次没有测 J6，无法确认 J6 setup 方向；"
                              "跳过 J5/J3/J1")
                elif not (j6_res.get("match")
                          and j6_res.get("verdict") == "clear"):
                    setup_gate_ok = False
                    ctx.error(
                        "J6 方向校验未通过，不能继续 J5/J3/J1 的 GYRO+J6 测试："
                        f"方向={j6_res['direction']} "
                        f"期望={j6_res.get('expected_text') or '?'} "
                        f"判定={j6_res['verdict']}；请先修正/重测 J6")
                else:
                    ctx.ok("J6 门禁通过，继续 J5/J3/J1")

                # J1/J3/J5：J6 转到 setup 角并保持，GYRO 测竖直轴。
                if setup_gate_ok:
                    arm.movej([float(v) for v in home_q], speed=speed)
                    _dxl_settle(ctx, arm, n)
                    ctx.sleep(max(0.0, opt.settle_delay))
                    setup_q = list(home_q)
                    if abs(opt.setup_j6_deg) > 1e-9:
                        target = list(home_q)
                        target[j6_idx] = (home_q[j6_idx]
                                          + math.radians(opt.setup_j6_deg))
                        lo = float(fw_min[j6_idx]) + math.radians(opt.margin_deg)
                        hi = float(fw_max[j6_idx]) - math.radians(opt.margin_deg)
                        clamped = min(max(target[j6_idx], lo), hi)
                        if abs(clamped - target[j6_idx]) > 1e-9:
                            target[j6_idx] = clamped
                            ctx.warn(
                                f"J6 setup {opt.setup_j6_deg:+g}° 超出 "
                                f"[{math.degrees(lo):+.2f}, "
                                f"{math.degrees(hi):+.2f}]°，"
                                f"已夹到 {math.degrees(clamped):+.2f}°")
                        arm.movej([float(v) for v in target], speed=speed)
                        _dxl_settle(ctx, arm, n)
                        ctx.sleep(max(0.0, opt.settle_delay))
                        try:
                            q_meas = [float(v) for v in _dxl_q(arm)]
                        except Exception:        # noqa: BLE001
                            q_meas = []
                        setup_q = q_meas if len(q_meas) == n else target
                        ctx.info(
                            f"J6 setup 实测 "
                            f"{math.degrees(setup_q[j6_idx]):+.2f}°")

                    _dxl_enter_gyro(port, opt.timeout)
                    poller = _DxlGyroPoller(port, hz=opt.gyro_poll_hz)
                    poller.start()
                    try:
                        for joint in setup_joints:
                            step += 1
                            ctx.progress(step / total, f"J{joint} GYRO+J6")
                            ctx.info(
                                f"[{step}/{total}] J{joint} GYRO + J6 setup "
                                f"({opt.setup_j6_deg:+g}°)："
                                "0位 -> +limit -> 回0位 -> -limit -> 回0位")
                            ctx.sleep(0.5)
                            res = _dxl_annotate(_dxl_run_gyro(
                                ctx, arm, joint, setup_q, n, opt, speed,
                                poller, fw_min, fw_max), expected_map)
                            results.append(res)
                            _dxl_log_result(ctx, res)
                    finally:
                        poller.stop()
                        poller = None

                # 收尾回 0 位（中止/急停时不强求）
                try:
                    arm.movej([float(v) for v in home_q], speed=speed)
                    _dxl_settle(ctx, arm, n)
                    ctx.ok("最后已回到 0 位")
                except Exception as exc:         # noqa: BLE001
                    ctx.warn(f"收尾回 0 位失败：{exc.__class__.__name__}: {exc}")
            finally:
                if poller is not None:
                    try:
                        poller.stop()
                    except Exception:            # noqa: BLE001
                        pass

            payload = {
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "home_q": home_q,
                "setup_q": setup_q,
                "config": {
                    "span_deg": opt.span_deg,
                    "setup_j6_deg": opt.setup_j6_deg,
                    "speed": speed,
                    "margin_deg": opt.margin_deg,
                    "closure_tol_deg": opt.closure_tol_deg,
                    "expected": {str(k): v for k, v in expected_map.items()},
                    "setup_gate_ok": setup_gate_ok,
                },
                "results": results,
            }
            report = _dxl_save_report(ctx, payload)

            summary = "; ".join(
                f"J{r['joint']}={r['direction']}({r['verdict']},"
                f"{'ok' if r.get('match') else 'REVERSED'})"
                for r in results) or "无结果"
            if not setup_gate_ok:
                summary += "; J6 gate FAILED"
            bad = [r for r in results
                   if r.get("verdict") != "clear" or not r.get("match")]
            data = {"results": results, "setup_gate_ok": setup_gate_ok,
                    "report": report}
            if bad or not setup_gate_ok:
                names = "、".join(f"J{r['joint']}" for r in bad) or "J5/J3/J1"
                return ctx.fail(f"未通过：{names}（{summary}）", data=data)
            return ctx.pass_("全部方向正确（DXL）：" + summary, data=data)


def _dxl_exp_text(value) -> str:
    if isinstance(value, (tuple, list)) and len(value) == 2:
        return f"({value[0]},{value[1]})"
    return str(value)


def _dxl_log_result(ctx, res: dict) -> None:
    clos = res["closures"]
    ctx.info(
        f"J{res['joint']} {res['method']} axis={res['axis']} "
        f"方向={res['direction']} 幅度={res['magnitude']:.2f}° "
        f"回零={clos['after_plus']:+.2f}/{clos['after_minus']:+.2f}° "
        f"期望={res.get('expected_text') or '?'} "
        f"{'匹配' if res.get('match') else 'REVERSED'} "
        f"[{res['verdict']}]")
