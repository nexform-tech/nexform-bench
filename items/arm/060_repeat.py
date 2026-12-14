# -*- coding: utf-8 -*-
"""重复定位精度：零重力记录目标点 → N 次 movej_sync 往返 → 按 TCP 散布判定。

流程（简版）：

1. 回零，进入零重力，记录初始点 q0；
2. 弹窗提示操作员拖动末端到目标点，按回车（「是」）记录 q_target；
3. 退出零重力，回到 q0；
4. 重复 N（默认 5）次：`movej_sync` 到 q_target，停稳 `hold_s`（默认 10 s），
   记录 TCP；再 `movej_sync` 回 q0；
5. 按 N 次 TCP 位置的最大散布（mm）判定；
6. **阻塞等待操作员拆除末端水平仪**（按回车/「是」继续），拆完才允许下一项开始。
   判据 `remove_level_prompt` 可关掉（默认为 true）。

为什么用固定关节角 + `movej_sync`：每轮起点/目标完全相同，固件走 S 曲线到点，
测到的是机械臂的重复定位精度。轨迹录制 + `joint_follow` 回放测的是流式回放
一致性（终点取决于最后一条参考帧和交接时刻），不能当重复定位精度用。

测量基准是**停稳后的实测 TCP**（固件 FK），不是指令角；指令与实际之间的固定
偏差在每轮是共模的，极差里自然消掉。
"""

import math

ITEM = {
    "id": "arm.repeat",
    "title": "重复定位精度（movej_sync）",
    "domain": "arm",
    "order": 60,
    "requires": ["stm32"],
    "description": "零重力拖到目标点 → 记录关节角 → N 次 movej_sync 往返，"
                   "停稳 10 s 后按 TCP 散布判定。",
    # 测量本身约 1~2 min；结束后还要等操作员拆除末端水平仪，留足余量。
    "timeout_s": 900,
    "criteria": {
        "rounds": 5,
        "home_first": True,         # 先回零再进零重力（从已知位姿开始）
        "hold_s": 10.0,             # 到点后停稳多久再测
        "settle_s": 0.3,            # 回初始点后的缓冲
        "stop_settle_s": 0.8,       # zero_g_stop 是异步的
        "enter_settle_s": 0.1,      # 进入零重力后记录 q0 前的稳定时间
        "speed": 0.0,               # 0 = 用 config arm.speed
        "arrive_tol_rad": 0.06,     # movej_sync 静差容忍（SDK 默认 0.03 太紧）
        "min_span_rad": 0.05,       # 拖动行程太小 = 没真正拖
        "max_range_mm": 0.5,        # 原产线默认；真机标定后再收紧
        "limit_margin_rad": 0.02,   # 目标点越软限超过它就直接失败
        # 0 = 一直等操作员按回车。**不要**加超时默认放行：操作员还扶着臂时
        # 自动往下走会突然动臂。真要兜底由本项 timeout_s 触发安全停止。
        "prompt_timeout_s": 0.0,
        # 结束后阻塞提示拆除末端水平仪；不装水平仪的台架可在 criteria.yaml
        # 的 arm.repeat 里设为 false。
        "remove_level_prompt": True,
    },
}


def _q_of(arm):
    """当前实测关节角（走状态帧，零重力拖动期间取到的是实时值）。"""
    state = arm.get_state().value
    return [float(v) for v in state.q]


def _move_sync(ctx, arm, target, *, speed: float, tol: float) -> None:
    """`movej_sync` 到点；静差在 tol 内就继续，不因 SDK 的 0.03 判据失败。"""
    try:
        arm.movej_sync(target, speed=speed)
    except Exception:                            # noqa: BLE001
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
    stop_settle = max(0.0, float(ctx.criteria("stop_settle_s", 0.8)))
    enter_settle = max(0.0, float(ctx.criteria("enter_settle_s", 0.1)))
    tol = max(0.0, float(ctx.criteria("arrive_tol_rad", 0.06)))
    min_span = max(0.0, float(ctx.criteria("min_span_rad", 0.05)))
    max_range = float(ctx.criteria("max_range_mm", 0.5))
    margin = max(0.0, float(ctx.criteria("limit_margin_rad", 0.02)))
    prompt_timeout = max(0.0, float(ctx.criteria("prompt_timeout_s", 0.0)))
    speed = float(ctx.criteria("speed", 0.0) or 0.0)
    if speed <= 0.0:
        speed = float(hw.section("arm").get("speed") or 0.2)
    speed = min(1.0, max(0.05, speed))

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

        # ── 零重力记录目标点 ────────────────────────────────────────────
        ctx.info("进入零重力，准备记录目标点")
        with arm.zero_g():
            ctx.sleep(enter_settle)
            q0 = _q_of(arm)
            ctx.info("初始点 q0：" + " ".join(f"{v:+.3f}" for v in q0))
            if not ctx.confirm(
                    "已进入零重力：请把末端拖到目标点并保持不动，"
                    "然后按回车（「是」）记录。",
                    default=True, timeout_s=prompt_timeout):
                return ctx.fail("操作员取消（未记录目标点）")
            q_target = _q_of(arm)
        ctx.sleep(stop_settle)
        ctx.info("目标点 q_target：" + " ".join(f"{v:+.3f}" for v in q_target))

        span = max((abs(a - b) for a, b in zip(q0, q_target)), default=0.0)
        if span < min_span:
            return ctx.fail(
                f"没有检测到有效拖动（行程 {span:.3f} rad < {min_span:g}）")

        # 目标点必须在软限位内：越限 movej_sync 会被固件拒绝。
        bad = []
        target = []
        for index, (value, param) in enumerate(zip(q_target, params), 1):
            lo, hi = float(param.q_min), float(param.q_max)
            if value < lo - margin or value > hi + margin:
                bad.append(f"J{index}={value:+.4f}∉[{lo:+.4f},{hi:+.4f}]")
            target.append(min(hi, max(lo, value)))
        if bad:
            return ctx.fail("目标点越软限位：" + "，".join(bad)
                            + "；请在限位内重新拖动")
        if any(abs(a - b) > 1e-9 for a, b in zip(target, q_target)):
            ctx.warn("目标点贴到软限位，已按限位值收拢")

        # ── 回到初始点 ──────────────────────────────────────────────────
        ctx.info("回到初始点")
        _move_sync(ctx, arm, q0, speed=speed, tol=tol)
        ctx.sleep(settle)

        # ── N 次 movej_sync 往返 ────────────────────────────────────────
        points = []
        joints = []
        for index in range(rounds):
            label = f"第 {index + 1}/{rounds} 轮"
            ctx.progress(0.15 + 0.75 * index / rounds, label)
            ctx.info(f"[{label}] movej_sync 到目标点")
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

        # 末端还装着水平仪：拆完才允许下一项开始（阻塞，按回车继续）。
        if bool(ctx.criteria("remove_level_prompt", True)):
            ctx.info("重复定位测量完成：请拆除末端水平仪")
            while not ctx.confirm(
                    "重复定位测量完成。请先拆除末端水平仪，拆完后按回车"
                    "（「是」）继续。",
                    default=True, timeout_s=prompt_timeout):
                ctx.warn("水平仪尚未拆除，请拆完后再按回车继续。")

    data = {"tcp_mm": points, "range_mm": round(worst, 4),
            "axis_range_mm": [round(v, 4) for v in axis],
            "joint_range_deg": [round(v, 4) for v in joint_deg],
            "q0": q0, "q_target": target}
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
