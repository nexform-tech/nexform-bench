# -*- coding: utf-8 -*-
"""方向检查：逐轴小幅动作，确认转向与期望一致、其它轴无明显串扰。

两种判据：

- **编码器**（始终启用）：单关节步进 δ 后，目标轴实测位移与指令同号且达到
  ``min_travel_ratio``，非目标轴位移不超过 ``crosstalk_tol_deg``。
- **末端 IMU**（``config/hardware.yaml`` 的 ``imu.enabled`` 为 true 时启用）：
  用维特 WT9011DCL 测末端真实旋转矢量，与正运动学算出的关节轴同向。
  编码器只能证明「电机照指令动了」，IMU 才能证明「连杆绕对的轴转」。
  IMU 不可用时按配置失败，不会静默退化成编码器判据。

IMU 安装标定：``imu.cal_file``（默认 ``var/imu_mount.json``）优先，否则用内置
标定。换夹爪/支架/传感器后，用 ``--set imu_calibrate=true`` 单独跑一次标定：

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
    from _common import direction

    q_min = [float(v) for v in direction.FW_QMIN[:n]]
    q_max = [float(v) for v in direction.FW_QMAX[:n]]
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

    if not ctx.confirm("确认环境安全、急停在手，开始方向检测？", default=False):
        return ctx.fail("操作员取消方向检查")

    from _common import bench_hw as hw
    from _common import direction as dc

    cfg = hw.section("arm")
    step = float(cfg.get("step_rad") or 0.05)
    speed = float(cfg.get("speed") or 0.2)
    settle = float(ctx.criteria("settle_s", 0.5))
    tol = math.radians(float(ctx.criteria("crosstalk_tol_deg", 1.0)))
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
            from _common import imu as imu_mod
        except ImportError as exc:
            return ctx.fail(f"IMU 需要 numpy 与 pyserial（pip install '.[imu]'）：{exc}")
        try:
            reader = imu_mod.WitMotionUSB(
                str(imu_cfg.get("port") or ""),
                log=lambda text, level="info": ctx.log(str(text), level),
            ).open()
            reader.read_mode(attempts=2)
            if not calibrate:
                mount = imu_mod.load_mount(cal_file, log=ctx.log)
                ctx.info(f"IMU 标定来源：{mount['source']}（gap={mount['gap']:.1f}）")
        except Exception as exc:                 # noqa: BLE001
            if reader is not None:
                reader.close()
            return ctx.fail(f"IMU 不可用：{exc.__class__.__name__}: {exc}；"
                            "如不使用 IMU 请把 imu.enabled 设为 false")

    try:
        with hw.arm_session(ctx, enable=True) as arm:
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
                raw_cal = imu_cfg.get("cal_q_deg") or imu_mod.DEFAULT_CAL_Q_DEG
                try:
                    if isinstance(raw_cal, (list, tuple)):
                        cal_target = [math.radians(float(v)) for v in raw_cal]
                        if len(cal_target) != 7:
                            raise ValueError(
                                f"标定姿态需要 7 个角度，收到 {len(cal_target)} 个")
                    else:
                        cal_target = imu_mod.parse_cal_q(str(raw_cal))
                except (TypeError, ValueError) as exc:
                    return ctx.fail(str(exc))
                _cal_pose(ctx, arm, cal_target, cal_speed, (q_min, q_max))
                ctx.info("标定姿态到位，开始逐轴采样")

            rows = []
            imu_recs = {}
            for index in range(n):
                target, delta = dc.plan_step(index, q0, step, q_min, q_max)
                if abs(float(delta)) < 1e-9:
                    ctx.error(f"J{index + 1} 两边余地都不足 {dc.MIN_STEP_DEG:g}°，"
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
                        arm.movej(q0, speed=speed)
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
                    verdict = dc.classify(index, float(delta), dq,
                                          crosstalk_tol_rad=tol,
                                          min_travel_ratio=min_ratio)
                    imu_v = None
                    if reader is not None and mount is not None:
                        imu_v = imu_mod.imu_verdict(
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
                                   w_quat=imu_mod.delta_rotvec(snap_b.quat,
                                                               snap_a.quat))

                    imu_ok = True if imu_v is None else bool(imu_v.get("ok"))
                    ok = verdict.status == dc.STATUS_PASS and imu_ok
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
                            f"{'PASS' if verdict.status == dc.STATUS_PASS else 'FAIL'}",
                            "info" if verdict.status == dc.STATUS_PASS else "warn")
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
                cal = imu_mod.calibrate(imu_recs, log=ctx.log)
                if cal.get("ok"):
                    saved = imu_mod.save_mount(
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
                            f"{imu_mod.MIN_SOLVE_GAP:g} → PASS", "info")
                else:
                    ctx.error(f"IMU 安装标定失败：{cal.get('error') or '解不唯一'}"
                              f"（gap={cal.get('gap', 0):.2f}）")
            # 回到起始位形，便于后续项从已知位形开始
            try:
                arm.movej(q0, speed=speed)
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
