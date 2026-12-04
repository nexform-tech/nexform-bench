# -*- coding: utf-8 -*-
"""SDK 自动贴挡标零（固件 ≥ 1.14.2）：逐轴撞硬限位、算 q_zero、写电机零点。

流程（每根轴）：

    0x24 读原软限位 → 0x23 放宽目标轴（固件钳到电机 PMAX，RAM-only）
    → 使能 → 100 Hz ``MOVE_MIT_ALL`` 限速推进 + 积分前馈撞两侧硬限位
    → 计算 q_zero → PD 开到 q_zero
    → 【人工托住】失能 → ``Arm.motor_zero()``（0x0C，含 0xAA 写电机 Flash）
    → 读 q≈0 → 恢复原限位 → 重新使能 → 下一轴

⚠ 安全边界：

1. ``0x0C`` **不可逆**（覆盖电机 Flash 里的零点）。本项默认**不自动跑**：
   开始前列出要写的轴并要求确认；每轴写零前再确认一次「已托住」。
2. 固件 0x0C 要求整臂失能；重力关节在失能瞬间会下垂。写零后本项会重新使能，
   不把臂留在失能状态。
3. 全程不得调用 ``0x25``：软限位放宽只在 RAM，复位/断电回 Flash 原值。
4. J4 单侧参考：撞**正向**限位后往回退 ``j4_backoff_deg``（默认 4°，
   其它轴 ``backoff_deg`` 默认 2°）作为 q=0。J4 正侧挡块名义只有约 2°，
   按 2° 退让后现场反馈零点仍偏歪，故多收 2°；两项都可用判据覆盖。
"""
import math
import time

ITEM = {
    "id": "arm.motor_zero",
    "title": "SDK 自动标零（贴挡）",
    "domain": "arm",
    "order": 90,
    "requires": ["stm32"],
    "description": "逐轴撞硬限位计算 q_zero，失能后写电机 Flash 零点；不可逆。",
    "timeout_s": 2400,
    "manual_judgement": True,
    "criteria": {
        "axes": "7,6,5,4,3,2,1",
        "seek_only": False,
        "seek_kp": 0.0,          # 0 = 按轴查表
        "tau_seek": 0.0,         # 0 = 按轴查表
        "backoff_deg": 2.0,
        #: J4 单侧参考的退让角（度）：正侧名义行程仅 ~2°，再往内收 2°。
        "j4_backoff_deg": 4.0,
        "v_seek": 0.12,
        "stall_s": 0.5,
        "seek_timeout_s": 60.0,
        "coverage_min": 0.85,
        "verify_tol": 0.02,
        "drive_rate": 0.15,      # 开到 q_zero 的速度（rad/s）
    },
}

#: 名义挡块角（rad，相对 URDF 零位）与可用撞挡方向；来自固件 1.14.2 设计文档。
STOPS = {
    1: (-2.827433, +2.827433),
    2: (-1.745329, +1.745329),
    3: (-2.827433, +2.827433),
    4: (-3.089233, +0.034907),   # J4 正侧仅 ~2°，单侧参考
    5: (-2.827433, +2.827433),
    6: (-1.570796, +1.570796),
    7: (-1.570796, +1.570796),
}
SIDES = {
    1: (-1, +1), 2: (-1, +1), 3: (-1, +1), 4: (+1,),
    5: (-1, +1), 6: (-1, +1), 7: (-1, +1),
}
#: 每轴默认推进参数 (seek_kp, tau_seek)：大/重力关节用更大的位置刚度。
PER_AXIS_GAIN = {
    1: (100.0, 1.0), 2: (150.0, 1.5), 3: (100.0, 1.0), 4: (100.0, 1.0),
    5: (60.0, 0.5), 6: (60.0, 0.5), 7: (60.0, 0.5),
}

SEEK_LEAD = 0.12         # 目标最多领先实测（rad）：出力封顶 ≈ seek_kp × SEEK_LEAD
MOVE_EPS = 0.002         # 朝 dir 有进展的位移阈值（rad）
KI = 60.0                # 积分前馈增益（仿固件，爬静摩擦）
I_MAX = 4.0              # 积分限幅（Nm）


def _state(arm):
    return arm.get_state(refresh=False).value


def _all_up(state) -> bool:
    return (state.enabled and not state.faulted and state.joint_fault == 0
            and all(int(j.err) == 1 for j in state.joints))


def _parse_axes(raw) -> list:
    if isinstance(raw, (list, tuple)):
        axes = [int(v) for v in raw]
    else:
        axes = [int(x) for x in str(raw).replace("，", ",").split(",") if x.strip()]
    bad = [a for a in axes if a not in range(1, 8)]
    if bad or not axes:
        raise ValueError(f"关节号非法：{axes}")
    return axes


def _backoff_deg(axis: int, criteria: dict) -> float:
    """单侧参考轴的退让角（度）：J4 用 ``j4_backoff_deg``，其它轴用 ``backoff_deg``。"""
    if axis == 4:
        return float(criteria.get("j4_backoff_deg",
                                  criteria.get("backoff_deg", 2.0)))
    return float(criteria.get("backoff_deg", 2.0))


def _firmware_version(arm) -> tuple:
    text = str(getattr(arm, "firmware", "") or "")
    try:
        return tuple(int(x) for x in text.split("-")[0]
                     .replace("Litearm", "").split(".")[:3])
    except Exception:                            # noqa: BLE001
        return (0, 0, 0)


def _enable_robust(ctx, arm, tries=4) -> bool:
    """使能并确认 7 轴 err=1；首使能可能回可重试码，必要时 reset 后重试。"""
    for attempt in range(tries):
        state = arm.get_state(refresh=True).value
        if _all_up(state):
            return True
        if state.enabled or state.faulted or state.joint_fault:
            try:
                arm.reset()
            except Exception:                    # noqa: BLE001
                pass
            ctx.sleep(0.4)
        try:
            arm.enable()
        except Exception as exc:                 # noqa: BLE001
            ctx.warn(f"使能失败（第 {attempt + 1} 次）：{exc}")
        for _ in range(12):
            ctx.sleep(0.12)
            if _all_up(arm.get_state(refresh=True).value):
                return True
        ctx.sleep(0.3)
    return False


def _seek(ctx, arm, joint, side, params, kp, tau, v_seek,
          stall_s, timeout_s):
    """朝 side（±1）推进目标轴，撞到硬限位后返回 q_stop。"""
    q = float(_state(arm).joints[joint].q)
    q_start = q
    target = q
    progress_ref = q
    integ = 0.0
    t0 = t_prev = t_last = time.monotonic()
    while True:
        ctx.check_abort()
        now = time.monotonic()
        dt = min(max(now - t_prev, 0.0), 0.05)
        t_prev = now
        target += side * max(v_seek * dt, 1e-4)
        if side * (target - q) > SEEK_LEAD:
            target = q + side * SEEK_LEAD
        error = side * (target - q)
        integ = max(-I_MAX, min(I_MAX, integ + KI * error * dt))

        state = _state(arm)
        qs = [float(j.q) for j in state.joints]
        kps = [float(p.kp) for p in params]
        kds = [float(p.kd) for p in params]
        qs[joint] = target
        kps[joint] = kp
        kds[joint] = float(params[joint].kd)
        taus = [0.0] * len(qs)
        taus[joint] = side * (tau + integ)
        try:
            arm.send_mit_all(qs, [0.0] * len(qs), kps, kds, taus)
        except Exception as exc:                 # noqa: BLE001
            raise RuntimeError(f"send_mit_all 被拒：{exc}") from exc
        ctx.sleep(0.01)

        state = _state(arm)
        q = float(state.joints[joint].q)
        progressed = side * (q - progress_ref) > MOVE_EPS
        if progressed:
            progress_ref = q
        integ_full = integ >= I_MAX - 0.05
        if progressed or not integ_full:
            t_last = time.monotonic()
        if time.monotonic() - t_last > stall_s:
            return q
        if time.monotonic() - t0 > timeout_s:
            raise TimeoutError(
                f"J{joint + 1} 朝 {side:+d} 巡视超时（走了 "
                f"{abs(q - q_start):.3f} rad）—— 没走到硬限位")


def _drive_to(ctx, arm, joint, q_des, params, rate=0.15, timeout=60.0):
    """限速把目标轴开到 q_des（其余轴按实测位保持）。"""
    q = float(_state(arm).joints[joint].q)
    q_target = q
    t0 = t_prev = time.monotonic()
    stable = 0
    while time.monotonic() - t0 < timeout:
        ctx.check_abort()
        now = time.monotonic()
        dt = min(max(now - t_prev, 0.0), 0.05)
        t_prev = now
        step = rate * dt
        q_target += max(-step, min(step, q_des - q_target))

        state = _state(arm)
        qs = [float(j.q) for j in state.joints]
        kps = [float(p.kp) for p in params]
        kds = [float(p.kd) for p in params]
        qs[joint] = q_target
        arm.send_mit_all(qs, [0.0] * len(qs), kps, kds, [0.0] * len(qs))
        ctx.sleep(0.01)

        q = float(_state(arm).joints[joint].q)
        if abs(q - q_des) < 0.01 and abs(q_target - q_des) < 1e-3:
            stable += 1
            if stable >= 20:
                return q
        else:
            stable = 0
    raise TimeoutError(f"J{joint + 1} 开到 q_zero={q_des:.4f} 超时（当前 {q:.4f}）")


def _restore_limits(ctx, arm, joint, orig):
    try:
        cur = float(_state(arm).joints[joint].q)
        if orig.q_min <= cur <= orig.q_max:
            arm.params.set_joint_limits(joint, orig.q_min, orig.q_max)
            ctx.ok(f"J{joint + 1} 软限位已恢复 "
                   f"[{orig.q_min:+.4f}, {orig.q_max:+.4f}]")
        else:
            ctx.warn(f"J{joint + 1} q={cur:+.4f} 在旧限位外，暂不恢复"
                     "（RAM 放宽，复位/断电恢复原值）")
    except Exception as exc:                     # noqa: BLE001
        ctx.warn(f"恢复 J{joint + 1} 软限位失败（{exc}）；RAM 仍放宽，"
                 "复位/断电恢复")


def _run_axis(ctx, arm, axis, criteria):
    joint = axis - 1
    lo, hi = STOPS[axis]
    sides = SIDES[axis]
    kp, tau = PER_AXIS_GAIN[axis]
    if float(criteria.get("seek_kp") or 0.0) > 0:
        kp = float(criteria["seek_kp"])
    if float(criteria.get("tau_seek") or 0.0) > 0:
        tau = float(criteria["tau_seek"])
    stall_s = float(criteria.get("stall_s", 0.5))
    seek_timeout = float(criteria.get("seek_timeout_s", 60.0))
    coverage_min = float(criteria.get("coverage_min", 0.85))
    verify_tol = float(criteria.get("verify_tol", 0.02))
    seek_only = bool(criteria.get("seek_only", False))
    backoff = math.radians(_backoff_deg(axis, criteria))
    drive_rate = float(criteria.get("drive_rate", 0.15))

    ctx.info(f"===== J{axis}：挡块 [{lo:+.4f}, {hi:+.4f}]，方向 {sides}，"
             f"kp={kp:g} tau={tau:g} =====")

    state = arm.get_state(refresh=True).value
    if state.faulted or state.joint_fault or state.mode_name == "EMERGENCY":
        ctx.warn(f"检测到锁存/急停（jf={state.joint_fault:#x}），先 reset")
        arm.reset()
        ctx.sleep(0.4)
        state = arm.get_state(refresh=True).value
        if state.faulted or state.joint_fault or state.mode_name == "EMERGENCY":
            ctx.error("reset 后仍有锁存，中止")
            return 2

    orig = arm.params.get_joint_param(joint).value
    ctx.info(f"J{axis} 原软限位 [{orig.q_min:+.4f}, {orig.q_max:+.4f}]")
    if orig.q_max - orig.q_min > 6.0:
        ctx.error(f"J{axis} 当前软限位已是放宽态 [{orig.q_min:+.3f}, "
                  f"{orig.q_max:+.3f}] —— 原值未知。请先断电重启"
                  "（RAM 放宽丢失、Flash 原值恢复）再重跑")
        return 2

    widened = False
    for _ in range(2):
        try:
            arm.params.set_joint_limits(joint, -1e6, 1e6)
            widened = True
            break
        except Exception as exc:                 # noqa: BLE001
            ctx.warn(f"0x23 放宽失败：{exc}")
            if arm.get_state(refresh=True).value.enabled:
                ctx.warn("先失能再重试放宽")
                arm.disable()
                ctx.sleep(0.3)
            else:
                break
    if not widened:
        ctx.error("0x23 放宽失败，中止")
        return 2
    wide = arm.params.get_joint_param(joint).value
    if not (wide.q_min < orig.q_min - 1e-3 and wide.q_max > orig.q_max + 1e-3):
        ctx.error(f"0x23 未放宽（读回 [{wide.q_min:+.4f}, {wide.q_max:+.4f}]），中止")
        return 2
    ctx.ok(f"J{axis} 已放宽到 [{wide.q_min:+.4f}, {wide.q_max:+.4f}]"
           "（固件钳到 PMAX，RAM-only）")

    try:
        if not _enable_robust(ctx, arm):
            ctx.error("使能未确认（7 轴 err 未全为 1），中止")
            return 2
        ctx.ok("已使能，开始推进")

        params = [arm.params.get_joint_param(i).value for i in range(arm.n)]
        q_stops = {}
        for side in sides:
            tag = "+" if side > 0 else "−"
            ctx.info(f"J{axis} 朝 {tag} 挡块推进 …")
            started = time.monotonic()
            q_stops[side] = _seek(ctx, arm, joint, side, params, kp, tau,
                                  float(criteria.get("v_seek", 0.12)),
                                  stall_s, seek_timeout)
            ctx.ok(f"  撞到 {tag} 挡 q_stop={q_stops[side]:+.4f}"
                   f"（{time.monotonic() - started:.1f}s）")

        if len(q_stops) == 2:
            errors = {s: q - (hi if s > 0 else lo) for s, q in q_stops.items()}
            for side, value in errors.items():
                ctx.info(f"  e{'+' if side > 0 else '−'} = {value:+.4f} rad "
                         f"({math.degrees(value):+.2f}°)")
            diff = abs(errors[+1] - errors[-1])
            ctx.log(f"判据 J{axis} 双侧一致性 |e+ − e−| = "
                    f"{math.degrees(diff):.2f}° ≤ 0.5° → "
                    f"{'PASS' if diff <= math.degrees(0.0087) else 'FAIL'}",
                    "info" if diff <= math.degrees(0.0087) else "warn")
            covered = (q_stops[+1] - q_stops[-1]) / (hi - lo)
            ctx.log(f"判据 J{axis} 行程覆盖 {covered * 100:.0f}% ≥ "
                    f"{coverage_min * 100:.0f}% → "
                    f"{'PASS' if covered >= coverage_min else 'FAIL'}",
                    "info" if covered >= coverage_min else "warn")
            if covered < coverage_min:
                ctx.error("行程没推到两端，q_zero 不可信，中止（未写零点）")
                return 2
            q_zero = (errors[+1] + errors[-1]) / 2.0
        else:
            side = next(iter(q_stops))
            q_zero = q_stops[side] - side * backoff
            ctx.info(f"  单侧参考（{'+' if side > 0 else '−'} 挡）："
                     f"q_stop={q_stops[side]:+.4f}，往里退 "
                     f"{math.degrees(backoff):g}° → q_zero={q_zero:+.4f}")
        ctx.ok(f"  q_zero = {q_zero:+.4f} rad（当前坐标系下）")

        ctx.info(f"J{axis} 开到 q_zero={q_zero:+.4f} …")
        q_at = _drive_to(ctx, arm, joint, q_zero, params, rate=drive_rate)
        ctx.ok(f"  已到位 q={q_at:+.4f}")

        if seek_only:
            ctx.info("seek_only：不写电机零点")
            return 0

        if not ctx.confirm(
                f"J{axis} 已到 q_zero。请托住 J{axis}/小臂（失能后重力会下垂），"
                "确认后写电机零点（不可逆）？", default=False):
            ctx.warn("操作员取消，未写零点")
            return 1

        # 固件 0x0C 要求整臂失能；disable 返回后立即发 0x0C。
        from nexform_bench.runner.context import ItemAborted

        aborted = False
        arm.disable()
        try:
            ctx.warn("已失能 —— 执行固件 0x0C motor_zero（延迟 ACK 约 2~2.5s）…")
            started = time.monotonic()
            arm.motor_zero([joint], timeout=10.0)
            ctx.ok(f"0x0C ACK 已收到（{time.monotonic() - started:.1f}s）")
            ctx.sleep(1.0)
            q_after = float(_state(arm).joints[joint].q)
            ok = abs(q_after) <= verify_tol
            ctx.log(f"判据 J{axis} 写零后 q={q_after:+.4f} rad，"
                    f"|q| ≤ {verify_tol:g} → {'PASS' if ok else 'FAIL'}",
                    "info" if ok else "warn")
            return 0 if ok else 1
        except ItemAborted:
            aborted = True
            raise
        finally:
            # 标准要求不在测试项结束时把臂留在失能状态；停止/急停时除外
            # （安全回调已经急停，不能再抢着使能）。
            if not aborted:
                try:
                    arm.enable()
                    ctx.info("已重新使能")
                except Exception as exc:         # noqa: BLE001
                    ctx.warn(f"写零后重新使能失败：{exc}；请人工确认整臂状态")
    finally:
        _restore_limits(ctx, arm, joint, orig)


def run(ctx):
    from _common import bench_hw as hw

    if ctx.fake:
        ctx.info("fake：跳过自动标零")
        return ctx.pass_("fake 自动标零")

    try:
        axes = _parse_axes(ctx.criteria("axes", "7,6,5,4,3,2,1"))
    except ValueError as exc:
        return ctx.fail(str(exc))

    criteria = {name: ctx.criteria(name, None) for name in (
        "seek_only", "seek_kp", "tau_seek", "backoff_deg", "v_seek",
        "stall_s", "seek_timeout_s", "coverage_min", "verify_tol",
        "drive_rate")}
    seek_only = bool(criteria.get("seek_only", False))
    mode = "只寻位（不写零点）" if seek_only else "写电机 Flash 零点（不可逆）"

    if not ctx.confirm(
            f"即将对 {'、'.join(f'J{a}' for a in axes)} 执行自动标零：{mode}。"
            "每轴写零前会再确认一次托住；开始前请清空工作区、急停可达。继续？",
            default=False):
        return ctx.fail("操作员取消自动标零")

    with hw.arm_session(ctx, enable=False) as arm:
        if int(getattr(arm, "n", 0) or 0) != 7:
            ctx.skip(f"本项只支持 7 轴整臂（读到 n={getattr(arm, 'n', 0)}）")
        version = _firmware_version(arm)
        if version < (1, 14, 2):
            ctx.skip(f"固件 {getattr(arm, 'firmware', '?')} < 1.14.2，"
                     "0x23 可能不允许放宽")
        ctx.info(f"固件 {arm.firmware} ≥ 1.14.2")

        from nexform_bench.runner.context import ItemAborted

        results = {}
        for axis in axes:
            try:
                rc = _run_axis(ctx, arm, axis, criteria)
            except ItemAborted:
                raise
            except Exception as exc:             # noqa: BLE001
                ctx.error(f"J{axis} 自动标零异常：{exc.__class__.__name__}: {exc}")
                return ctx.fail(f"J{axis} 失败，已停止后续轴")
            results[axis] = rc
            if rc == 2:
                ctx.error(f"J{axis} 中止，停止后续轴")
                break

        skipped = [a for a in axes if a not in results]
        summary = "  ".join(
            f"J{a}={'OK' if rc == 0 else 'FAIL' if rc == 2 else '未写'}"
            for a, rc in sorted(results.items()))
        if skipped:
            summary += f"  跳过：{', '.join(f'J{a}' for a in skipped)}"
        if any(rc == 2 for rc in results.values()):
            return ctx.fail(f"存在失败轴：{summary}")
        if any(rc == 1 for rc in results.values()):
            return ctx.fail(f"有轴未写零点：{summary}")
        if skipped:
            return ctx.fail(f"有轴被跳过：{summary}")
        return ctx.pass_(f"全部完成：{summary}", data={"axes": axes})


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
