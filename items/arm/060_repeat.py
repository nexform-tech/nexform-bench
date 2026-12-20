# -*- coding: utf-8 -*-
"""重复定位精度：零重力记录目标点 → N 次 movej_sync 往返 → 按 TCP 散布判定。

流程（简版）：

1. 回零，进入零重力，记录初始点 q0；
2. 弹窗提示操作员拖动末端到目标点，按回车（「是」）记录 q_target；
   拖动期间采样 TCP，用最后一段接近轨迹确定接近方向 v；
3. 退出零重力后**立即**用 movej_sync 交接并退到预接近点 q_pre
   （距目标沿 v 后退 `approach_back_mm`），避免进入 INIT 后看门狗
   fail-soft 掉力造成下垂；再到 q0；
4. 重复 N（默认 5）次：`movej_sync` 到 q_pre → `movej_sync` 到 q_target
   （最后一段沿 v 直线接近，避免从不确定方向撞千分尺），停稳 `hold_s`
   （默认 10 s）记录 TCP；再退回 q_pre → 回 q0；
5. 按 N 次 TCP 位置的最大散布（mm）判定。

为什么用固定关节角 + `movej_sync`：每轮起点/目标完全相同，固件走 S 曲线到点，
测到的是机械臂的重复定位精度。轨迹录制 + `joint_follow` 回放测的是流式回放
一致性（终点取决于最后一条参考帧和交接时刻），不能当重复定位精度用。

测量基准是**停稳后的实测 TCP**（固件 FK），不是指令角；指令与实际之间的固定
偏差在每轮是共模的，极差里自然消掉。
"""

import math
import threading
import time

ITEM = {
    "id": "arm.repeat",
    "title": "重复定位精度（movej_sync）",
    "domain": "arm",
    "order": 60,
    "requires": ["stm32"],
    "description": "零重力拖到目标点 → 记录关节角与接近方向 → N 次 movej_sync "
                   "经预接近点往返，停稳 10 s 后按 TCP 散布判定。",
    "timeout_s": 300,
    "criteria": {
        "rounds": 5,
        "home_first": True,         # 先回零再进零重力（从已知位姿开始）
        "hold_s": 10.0,             # 到点后停稳多久再测
        "settle_s": 0.3,            # 回初始点后的缓冲
        "exit_timeout_s": 2.0,      # 等固件退出 ZERO_G 的上限
        "enter_settle_s": 0.1,      # 进入零重力后记录 q0 前的稳定时间
        "speed": 0.0,               # 0 = 用 config arm.speed
        "arrive_tol_rad": 0.06,     # movej_sync 静差容忍（SDK 默认 0.03 太紧）
        "min_span_rad": 0.05,       # 拖动行程太小 = 没真正拖
        "max_range_mm": 0.5,        # 原产线默认；真机标定后再收紧
        "limit_margin_rad": 0.02,   # 目标点越软限超过它就直接失败
        # 预接近点：沿接近方向距目标后退多少 mm。接近方向默认从拖动轨迹推断；
        # 拖动轨迹不足时可用 approach_axis 显式指定（基坐标系单位向量，
        # 指向“运动到目标点”的方向）。
        "approach_back_mm": 20.0,
        "approach_axis": [],
        "drag_sample_hz": 10.0,
        # 0 = 一直等操作员按回车。**不要**加超时默认放行：操作员还扶着臂时
        # 自动往下走会突然动臂。真要兜底由本项 timeout_s 触发安全停止。
        "prompt_timeout_s": 0.0,
    },
}


def _q_of(arm):
    """当前实测关节角（走状态帧，零重力拖动期间取到的是实时值）。"""
    state = arm.get_state().value
    return [float(v) for v in state.q]


def _tcp_of(arm, timeout=0.5):
    """当前 TCP 位姿 [x,y,z,r,p,y]（米/弧度）；读不到返回 None。"""
    try:
        value = arm.get_tcp(timeout=timeout).value
    except Exception:                            # noqa: BLE001
        return None
    if not value or len(value) < 6:
        return None
    out = [float(v) for v in value[:6]]
    if not all(math.isfinite(v) for v in out):
        return None
    return out


def _sample_tcp_loop(arm, samples, stop, interval):
    while not stop.wait(interval):
        tcp = _tcp_of(arm, timeout=0.3)
        if tcp is not None:
            samples.append(tcp)


def _approach_dir(samples, target_pos, back_m):
    """从拖动采样里取接近方向（指向目标的单位向量）。

    从目标往回找最近一个距目标 >= ``back_m`` 的采样点，方向 = 目标 - 该点。
    找不到就用 >=2 mm 的最后一点；仍找不到返回 None。
    """
    pts = [list(p[:3]) for p in samples
           if len(p) >= 3 and all(math.isfinite(v) for v in p[:3])]
    for threshold in (back_m, 0.002):
        for point in reversed(pts):
            if math.dist(point, target_pos) >= threshold:
                vec = [t - p for t, p in zip(target_pos, point)]
                norm = math.sqrt(sum(v * v for v in vec))
                if norm > 1e-9:
                    return [v / norm for v in vec]
    return None


def _handoff_move_sync(ctx, arm, target, *, speed, tol, timeout=2.0):
    """零重力退出后立刻用 movej_sync 交接。

    退出后固件回 INIT：该模式不自动踢看门狗，空等 0.1 s 就进 fail-soft
    持位（τ=0）⇒ 臂往下掉一下。这里在退出帧生效前被拒（ERR 0x04 =
    仍在 ZERO_G）就 5 ms 重试，一退出立即被 MOVE_J 接管（持续踢看门狗）。
    """
    deadline = time.monotonic() + max(0.1, float(timeout))
    while True:
        try:
            _move_sync(ctx, arm, target, speed=speed, tol=tol)
            return
        except Exception as exc:                 # noqa: BLE001
            code = getattr(exc, "code", None)
            if code != 0x04 and "0x04" not in str(exc):
                raise
            if time.monotonic() >= deadline:
                raise
            ctx.sleep(0.005)


def _move_sync(ctx, arm, target, *, speed: float, tol: float) -> None:
    """`movej_sync` 到点；静差在 tol 内就继续，不因 SDK 的 0.03 判据失败。

    只容忍 `MotionTimeoutError`（控制静差）；固件拒绝（如 ERR 0x04 仍在
    零重力）必须原样抛出，不能被「当前已接近目标」吞掉。
    """
    try:
        arm.movej_sync(target, speed=speed)
    except Exception as exc:                     # noqa: BLE001
        if type(exc).__name__ != "MotionTimeoutError":
            raise
        err = max((abs(a - b) for a, b in zip(_q_of(arm), target)),
                  default=0.0)
        if err > tol:
            raise
        ctx.warn(f"movej_sync 未到位（{err:.3f} rad ≤ {tol:g}），继续")


def _tcp_mm(ctx, arm) -> list:
    tcp = None
    try:
        value = arm.get_tcp().value
        if value:
            tcp = [float(v) * 1000.0 for v in value[:3]]
    except Exception as exc:                     # noqa: BLE001
        ctx.warn(f"读 TCP 失败：{exc.__class__.__name__}: {exc}")
    if tcp is None:
        raise RuntimeError("读不到 TCP，无法计算重复定位散布")
    return tcp


def _max_spread_mm(points) -> float:
    worst = 0.0
    for i in range(len(points)):
        for j in range(i + 1, len(points)):
            worst = max(worst, float(math.dist(points[i], points[j])))
    return worst


def _axis_range_mm(points) -> list:
    return [max(p[k] for p in points) - min(p[k] for p in points)
            for k in range(3)]


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过重复定位")
        return ctx.pass_("fake 重复定位")

    from _common import bench_hw as hw

    rounds = max(1, int(ctx.criteria("rounds", 5)))
    hold = max(0.0, float(ctx.criteria("hold_s", 3.0)))
    settle = max(0.0, float(ctx.criteria("settle_s", 0.3)))
    exit_timeout = max(0.1, float(ctx.criteria("exit_timeout_s", 2.0)))
    enter_settle = max(0.0, float(ctx.criteria("enter_settle_s", 0.1)))
    tol = max(0.0, float(ctx.criteria("arrive_tol_rad", 0.06)))
    min_span = max(0.0, float(ctx.criteria("min_span_rad", 0.05)))
    max_range = float(ctx.criteria("max_range_mm", 0.5))
    margin = max(0.0, float(ctx.criteria("limit_margin_rad", 0.02)))
    back_mm = max(1.0, float(ctx.criteria("approach_back_mm", 20.0)))
    back_m = back_mm / 1000.0
    drag_hz = max(1.0, float(ctx.criteria("drag_sample_hz", 10.0)))
    prompt_timeout = max(0.0, float(ctx.criteria("prompt_timeout_s", 0.0)))
    speed = float(ctx.criteria("speed", 0.0) or 0.0)
    if speed <= 0.0:
        speed = float(hw.section("arm").get("speed") or 0.2)
    speed = min(1.0, max(0.05, speed))

    approach_axis = None
    raw_axis = ctx.criteria("approach_axis", []) or []
    if isinstance(raw_axis, (list, tuple)) and len(raw_axis) == 3:
        try:
            vec = [float(v) for v in raw_axis]
        except (TypeError, ValueError):
            vec = []
        norm = math.sqrt(sum(v * v for v in vec)) if vec else 0.0
        if norm > 1e-6 and all(math.isfinite(v) for v in vec):
            approach_axis = [v / norm for v in vec]

    with hw.arm_session(ctx, enable=True) as arm:
        reason = hw.check_gravity(ctx, arm)
        if reason:
            return ctx.fail(reason)
        if int(getattr(arm, "n", 0) or 0) != 7:
            return ctx.fail(f"重复定位需要 7 轴，当前 {arm.n} 轴")

        if bool(ctx.criteria("home_first", True)):
            ctx.info("重复定位：回零")
            arm.home(timeout=60.0)
            ctx.sleep(0.5)

        params = arm.params.all_joint_params()
        if len(params) != 7:
            return ctx.fail(f"关节参数只读到 {len(params)} 组，期望 7 组")

        # ── 零重力记录目标点（同时采样拖动轨迹推断接近方向）────────────
        ctx.info("进入零重力，准备记录目标点")
        with arm.zero_g():
            ctx.sleep(enter_settle)
            q0 = _q_of(arm)
            ctx.info("初始点 q0：" + " ".join(f"{v:+.3f}" for v in q0))
            samples = []
            tcp0 = _tcp_of(arm)
            if tcp0 is not None:
                samples.append(tcp0)
            stop_ev = threading.Event()
            sampler = threading.Thread(
                target=_sample_tcp_loop,
                args=(arm, samples, stop_ev, 1.0 / drag_hz),
                daemon=True)
            sampler.start()
            try:
                confirmed = ctx.confirm(
                    "已进入零重力：请把末端沿千分尺轴线拖到目标点并保持不动，"
                    "然后按回车（「是」）记录。",
                    default=True, timeout_s=prompt_timeout)
            finally:
                stop_ev.set()
                sampler.join(timeout=1.0)
            if not confirmed:
                return ctx.fail("操作员取消（未记录目标点）")
            q_target = _q_of(arm)
            tcp_target = _tcp_of(arm)
            if tcp_target is not None:
                samples.append(tcp_target)

            # 目标点必须在软限位内：越限 movej_sync 会被固件拒绝。
            bad = []
            target = []
            for index, (value, param) in enumerate(zip(q_target, params), 1):
                lo, hi = float(param.q_min), float(param.q_max)
                if value < lo - margin or value > hi + margin:
                    bad.append(f"J{index}={value:+.4f}∉[{lo:+.4f},{hi:+.4f}]")
                target.append(min(hi, max(lo, value)))

            span = max((abs(a - b) for a, b in zip(q0, q_target)),
                       default=0.0)
            approach_vec = approach_axis
            if (approach_vec is None and not bad
                    and tcp_target is not None):
                approach_vec = _approach_dir(samples, tcp_target[:3], back_m)

            pre_pose = None
            q_pre = None
            pre_error = ""
            if not bad and tcp_target is not None and approach_vec is not None:
                pre_pose = [
                    tcp_target[i] - approach_vec[i] * back_m for i in range(3)
                ] + tcp_target[3:6]
                try:
                    q_pre = [float(x) for x in arm.ik(
                        pre_pose, q_seed=target, timeout=3.0)]
                except Exception as exc:             # noqa: BLE001
                    pre_error = f"{exc.__class__.__name__}: {exc}"
                else:
                    bad_pre = []
                    for index, (value, param) in enumerate(
                            zip(q_pre, params), 1):
                        lo, hi = float(param.q_min), float(param.q_max)
                        if value < lo or value > hi:
                            bad_pre.append(
                                f"J{index}={value:+.4f}∉[{lo:+.4f},{hi:+.4f}]")
                    dq = max((abs(a - b) for a, b in zip(q_pre, target)),
                             default=0.0)
                    if bad_pre:
                        pre_error = "预接近点越软限位：" + "，".join(bad_pre)
                    elif dq > 0.6:
                        pre_error = (f"IK 解与目标位形相差 {dq:.2f} rad，"
                                     "可能换分支")
                    if pre_error:
                        q_pre = None

        # ── 零重力退出后立刻用 movej_sync 交接 ──────────────────────────
        # 退出后固件回到 INIT：该模式不自动踢看门狗，空等 0.1 s 就进
        # fail-soft 持位（τ=0）⇒ 臂往下掉一下。这里一退出就下发 movej_sync
        # （进 MOVE_J，持续踢看门狗）把臂稳住。
        if bad:
            return ctx.fail("目标点越软限位：" + "，".join(bad)
                            + "；请在限位内重新拖动")
        handoff = q_pre if q_pre is not None else target
        ctx.info("零重力退出：立即 movej_sync 到"
                 + ("预接近点（稳定交接，避免掉力下垂）"
                    if q_pre is not None else "目标点（稳定交接）"))
        _handoff_move_sync(ctx, arm, handoff, speed=speed, tol=tol,
                           timeout=exit_timeout)
        ctx.info("目标点 q_target：" + " ".join(f"{v:+.3f}" for v in q_target))

        if span < min_span:
            return ctx.fail(
                f"没有检测到有效拖动（行程 {span:.3f} rad < {min_span:g}）")
        if any(abs(a - b) > 1e-9 for a, b in zip(target, q_target)):
            ctx.warn("目标点贴到软限位，已按限位值收拢")
        if tcp_target is None:
            return ctx.fail("读不到目标点 TCP 位姿，无法确定接近方向")
        if approach_vec is None:
            return ctx.fail(
                "无法确定接近方向：拖动轨迹不足；请从远离千分尺处沿轴线"
                "拖到目标点，或在 criteria 配置 approach_axis")
        if q_pre is None:
            return ctx.fail(f"预接近点 IK 失败：{pre_error or '未知错误'}")
        ctx.info("接近方向（基坐标系）："
                 + " ".join(f"{v:+.3f}" for v in approach_vec)
                 + f"；预接近距离 {back_mm:g} mm")
        ctx.info("预接近点 TCP(mm)："
                 + " ".join(f"{v * 1000.0:+.3f}" for v in pre_pose[:3]))

        # ── 回到初始点 ──────────────────────────────────────────────────
        ctx.info("回到初始点")
        _move_sync(ctx, arm, q0, speed=speed, tol=tol)
        ctx.sleep(settle)

        # ── N 次 movej_sync 往返（经预接近点沿接近方向到目标点）──────────
        points = []
        joints = []
        for index in range(rounds):
            label = f"第 {index + 1}/{rounds} 轮"
            ctx.progress(0.15 + 0.75 * index / rounds, label)
            ctx.info(f"[{label}] movej_sync 到预接近点")
            _move_sync(ctx, arm, q_pre, speed=speed, tol=tol)
            ctx.info(f"[{label}] movej_sync 接近目标点"
                     f"（距 {back_mm:g} mm，沿接近方向）")
            _move_sync(ctx, arm, target, speed=speed, tol=tol)
            ctx.info(f"[{label}] 停稳 {hold:g}s 后测量")
            ctx.sleep(hold)
            tcp = _tcp_mm(ctx, arm)
            q = _q_of(arm)
            points.append(tcp)
            joints.append(q)
            delta = (float(math.dist(tcp, points[0])) if len(points) > 1
                     else 0.0)
            ctx.info(f"[{label}] TCP(mm)："
                     + " ".join(f"{v:+.3f}" for v in tcp)
                     + (f"；距首轮 {delta:.3f} mm" if len(points) > 1 else ""))
            ctx.info(f"[{label}] 退回预接近点")
            _move_sync(ctx, arm, q_pre, speed=speed, tol=tol)
            if index + 1 < rounds:
                _move_sync(ctx, arm, q0, speed=speed, tol=tol)
                ctx.sleep(settle)

        worst = _max_spread_mm(points)
        axis = _axis_range_mm(points)
        joint_deg = [math.degrees(max(q[k] for q in joints)
                                  - min(q[k] for q in joints))
                     for k in range(7)]
        ctx.info("TCP 各轴极差(mm)：" + " ".join(f"{v:.3f}" for v in axis))
        ctx.info("关节极差(°)：" + " ".join(f"{v:.3f}" for v in joint_deg))
        ctx.log(f"判据 最大散布 {worst:.3f} mm ≤ {max_range:g} mm → "
                f"{'PASS' if worst <= max_range else 'FAIL'}",
                "info" if worst <= max_range else "warn")

        # 收尾回初始点，保持使能（不失能）。
        ctx.info("测试结束，回到初始点")
        _move_sync(ctx, arm, q0, speed=speed, tol=tol)

    data = {"tcp_mm": points, "range_mm": round(worst, 4),
            "axis_range_mm": [round(v, 4) for v in axis],
            "joint_range_deg": [round(v, 4) for v in joint_deg],
            "q0": q0, "q_target": target,
            "q_pre_approach": q_pre,
            "approach_dir": [round(v, 6) for v in approach_vec],
            "approach_back_mm": back_mm}
    if worst > max_range:
        return ctx.fail(f"{rounds} 轮 TCP 最大散布 {worst:.3f} mm > "
                        f"{max_range:g} mm", data=data)
    return ctx.pass_(f"{rounds} 轮 TCP 最大散布 {worst:.3f} mm", data=data)


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
