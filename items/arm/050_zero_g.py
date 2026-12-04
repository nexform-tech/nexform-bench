# -*- coding: utf-8 -*-
"""零重力停位（多点位）：逐点 movej → 零重力保持 → 测各关节漂移。

协议按产线要求：

1. `movej` 到指定点位（`config/hardware.yaml` 的 `arm.zero_g_poses`）；
2. 进入零重力；
3. 保持 `hold_s`（默认 3 s），按 `sample_hz` 采样；
4. 与进入零重力后的基准比较，报每轴变化，超 `drift_fail_deg` 判失败。

**自动补偿调节**（`auto_tune`，默认开启）：

- 先把逐关节补偿参数设为 60%（`tune_start`）；
- 依次跑三个点位，**任一点失败立即停止**；
- 取该点漂移最大的关节，按末端 TCP 的 z 变化判断上漂还是下垂：
  上漂 → 补偿减 10 个百分点；下垂 → 加 10 个百分点；
- 重新跑三个点位，最多调整 `tune_max_rounds`（默认 3）次；
- 3 次后仍失败 → 判机械臂状态异常，测试失败并提示 **打回返修**；
- 全过程只写 RAM，结束后恢复原补偿参数，不写 Flash。

补偿参数默认 `drag_gain`（0x26 item16，固件默认 0.6，零重力拖动律实际使用）；
可用 `tune_param=gravity_scale` 切到 0x26 item7（注意当前固件零重力分支直接使用
未缩放的 RNEA，静态漂移是否响应需实测）。

变化用**位置**计算（不看上报 dq，dq 是 12-bit 量化）。每个点位的完整采样写到
`ctx.run_dir/traces/zero_g_P*.csv`。
"""

import math
import time

PARAM_ITEMS = {"gravity_scale": 7, "drag_gain": 16}

ITEM = {
    "id": "arm.zero_g",
    "title": "零重力停位（多点位）",
    "domain": "arm",
    "order": 50,
    "requires": ["stm32"],
    "description": "逐点零重力保持，自动调节逐关节补偿并判断机械臂是否需打回。",
    "timeout_s": 900,
    "criteria": {
        "hold_s": 3.0,            # 进零重力后保持多久
        "enter_settle_s": 0.1,    # 进入后取基准前的稳定时间
        "stop_settle_s": 0.8,     # zero_g_stop 是异步的
        "sample_hz": 50.0,
        "drift_warn_deg": 0.2,
        "drift_fail_deg": 0.5,    # 旧产线默认 0.5°
        "auto_tune": True,
        "tune_param": "drag_gain",   # drag_gain | gravity_scale
        "tune_start": 0.6,           # 默认补偿 60%
        "tune_step": 0.1,            # 每次 10 个百分点
        "tune_max_rounds": 3,        # 最多调整 3 次
        "tune_min": 0.0,
        "tune_max": 1.0,
        "tune_dir_eps_m": 0.00005,   # TCP z 变化小于它视为方向无法判定
    },
}


def _write_trace(ctx, name, samples):
    if ctx.run_dir is None:
        return None
    try:
        folder = ctx.run_dir / "traces"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("t_rel_s," + ",".join(f"q{i}" for i in range(1, 8)) + "\n")
            for t, q in samples:
                fh.write(f"{t:.4f}," + ",".join(f"{v:.6f}" for v in q) + "\n")
        return path
    except OSError as exc:
        ctx.warn(f"轨迹写入失败：{exc}")
        return None


def _tcp_z(arm):
    """当前法兰 z（米）；读不到返回 None。零重力下 GET_TCP 是只读命令，允许。"""
    try:
        value = arm.get_tcp(timeout=0.6).value
    except Exception:                            # noqa: BLE001 —— 方向判定可降级
        return None
    if not value or len(value) < 3:
        return None
    return float(value[2])


def _direction_from_z(z_ref, z_end, eps):
    """上漂 / 下垂；无法判定返回 None。z 下降 = 下垂。"""
    if z_ref is None or z_end is None:
        return None
    dz = float(z_end) - float(z_ref)
    if abs(dz) <= abs(float(eps)):
        return None
    return "sag" if dz < 0 else "float"


def _next_comp(current, direction, step, lo, hi):
    delta = abs(float(step)) if direction == "sag" else -abs(float(step))
    return min(float(hi), max(float(lo), float(current) + delta))


def _read_param(arm, item_id):
    values = list(getattr(arm.get_ff_vec(item_id, timeout=1.0), "value", None)
                  or [])
    if len(values) != 7:
        raise RuntimeError(f"0x26 item{item_id} 只读回 {len(values)} 个值")
    return [float(v) for v in values]


def _write_param(arm, item_id, values):
    arm.set_ff_vec(item_id, [float(v) for v in values])


def _run_pose(ctx, arm, hw, index, pose, *, speed, hold, enter_settle,
              stop_settle, hz, warn, fail):
    """跑一个点位，返回漂移结果。"""
    label = f"P{index}"
    ctx.info(f"[{label}] movej 到点位："
             + " ".join(f"{v:+.3f}" for v in pose))
    hw.move_near(ctx, arm, pose, speed=speed)
    ctx.sleep(0.5)
    q_move = hw.q_of(arm)
    ctx.info(f"[{label}] 到位 q：" + " ".join(f"{v:+.3f}" for v in q_move))

    with arm.zero_g():
        ctx.sleep(enter_settle)
        q_ref = hw.q_of(arm)
        z_ref = _tcp_z(arm)
        samples = []
        t0 = time.monotonic()
        while time.monotonic() - t0 < hold:
            state = arm.get_state(refresh=False).value
            q = list(state.q) if state is not None and state.q else None
            if q is not None:
                samples.append((time.monotonic() - t0, q))
            ctx.sleep(1.0 / hz)
        q_end = samples[-1][1] if samples else hw.q_of(arm)
        z_end = _tcp_z(arm)
    ctx.sleep(stop_settle)

    delta_end = [abs(a - b) for a, b in zip(q_end, q_ref)]
    peak = [0.0] * len(q_ref)
    for _t, q in samples:
        for joint in range(min(len(q), len(peak))):
            peak[joint] = max(peak[joint], abs(q[joint] - q_ref[joint]))
    deg_end = [math.degrees(v) for v in delta_end]
    deg_peak = [math.degrees(v) for v in peak]
    worst = max(deg_peak) if deg_peak else 0.0
    worst_joint = (max(range(len(deg_peak)), key=lambda i: deg_peak[i])
                   if deg_peak else 0)
    ok = worst <= fail
    ctx.info(f"[{label}] 3s 后 q：" + " ".join(f"{v:+.3f}" for v in q_end))
    ctx.info(f"[{label}] 每轴变化(°)（末端/最大）："
             + " ".join(f"{e:.3f}/{p:.3f}"
                        for e, p in zip(deg_end, deg_peak)))
    ctx.log(f"[{label}] 判据 最大变化 {worst:.3f}° ≤ {fail:g}° → "
            f"{'PASS' if ok else 'FAIL'}",
            "info" if ok else "warn")
    if worst > warn:
        ctx.warn(f"[{label}] 最大变化 {worst:.3f}° 超过告警线 {warn:g}°"
                 "（未判失败）")
    trace = _write_trace(ctx, f"zero_g_{label}.csv", samples)
    if trace:
        ctx.info(f"[{label}] 采样 {len(samples)} 点，轨迹 {trace}")
    return {
        "pose": index,
        "peak_deg": [round(v, 4) for v in deg_peak],
        "end_deg": [round(v, 4) for v in deg_end],
        "worst_deg": round(worst, 4),
        "worst_joint": int(worst_joint),
        "z_ref": z_ref,
        "z_end": z_end,
        "ok": bool(ok),
    }


def _run_points(ctx, arm, hw, poses, settings, *, stop_on_fail):
    results = []
    failures = []
    for index, pose in enumerate(poses, 1):
        result = _run_pose(ctx, arm, hw, index, pose, **settings)
        results.append(result)
        if not result["ok"]:
            failures.append(
                f"P{index} 最大变化 {result['worst_deg']:.3f}°")
            if stop_on_fail:
                break
    return results, failures


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过零重力")
        return ctx.pass_("fake 零重力")

    from _common import bench_hw as hw

    cfg = hw.section("arm")
    raw_poses = cfg.get("zero_g_poses") or []
    poses = [[float(v) for v in pose] for pose in raw_poses
             if isinstance(pose, (list, tuple)) and len(pose) == 7]
    if not poses:
        ctx.skip("config/hardware.yaml 未配置 arm.zero_g_poses（7 关节点位列表）")
    settings = {
        "speed": float(cfg.get("speed") or 0.2),
        "hold": max(0.5, float(ctx.criteria("hold_s", 3.0))),
        "enter_settle": max(0.0, float(ctx.criteria("enter_settle_s", 0.1))),
        "stop_settle": max(0.0, float(ctx.criteria("stop_settle_s", 0.8))),
        "hz": max(5.0, float(ctx.criteria("sample_hz", 50.0))),
        "warn": float(ctx.criteria("drift_warn_deg", 0.2)),
        "fail": float(ctx.criteria("drift_fail_deg", 0.5)),
    }
    auto_tune = bool(ctx.criteria("auto_tune", True))
    ctx.info(f"点位 {len(poses)} 个，每点零重力保持 {settings['hold']:g}s，"
             f"采样 {settings['hz']:g} Hz，判定线 {settings['fail']:g}°"
             + ("；自动补偿调节开启" if auto_tune else ""))

    with hw.arm_session(ctx, enable=True) as arm:
        if not auto_tune:
            results, failures = _run_points(
                ctx, arm, hw, poses, settings, stop_on_fail=False)
            _safe_home(ctx, arm)
            if failures:
                return ctx.fail("；".join(failures), data={"poses": results})
            return ctx.pass_(f"{len(poses)} 个点位均停住",
                             data={"poses": results})

        # ── 自动补偿调节 ────────────────────────────────────────────────
        param = str(ctx.criteria("tune_param", "drag_gain") or "drag_gain")
        if param not in PARAM_ITEMS:
            return ctx.fail(f"未知补偿参数 tune_param={param!r}"
                            f"（可选 {', '.join(sorted(PARAM_ITEMS))}）")
        item_id = PARAM_ITEMS[param]
        start = float(ctx.criteria("tune_start", 0.6))
        step = abs(float(ctx.criteria("tune_step", 0.1)))
        max_rounds = max(1, int(ctx.criteria("tune_max_rounds", 3)))
        lo = float(ctx.criteria("tune_min", 0.0))
        hi = float(ctx.criteria("tune_max", 1.0))
        eps = float(ctx.criteria("tune_dir_eps_m", 0.00005))
        if hi < lo:
            return ctx.fail(f"补偿范围无效：tune_min={lo:g} > tune_max={hi:g}")

        try:
            original = _read_param(arm, item_id)
        except Exception as exc:                 # noqa: BLE001
            return ctx.fail(
                f"读不到 {param}（0x26 item{item_id}）："
                f"{exc.__class__.__name__}: {exc}；"
                "可用 --set auto_tune=false 只测不调")
        values = [min(hi, max(lo, start))] * 7
        _write_param(arm, item_id, values)
        ctx.info(f"自动调参：{param} 全部关节设为 {start:g}"
                 f"（范围 [{lo:g}, {hi:g}]，步长 {step:g}，"
                 f"最多调整 {max_rounds} 次）")

        history = []
        last_results = []
        last_fail = None
        attempts = 0
        restored = False
        verdict = "arm_bad"
        try:
            while True:
                results, failures = _run_points(
                    ctx, arm, hw, poses, settings, stop_on_fail=True)
                last_results = results
                if not failures:
                    verdict = "pass"
                    break
                last_fail = results[-1]
                if attempts >= max_rounds:
                    verdict = "arm_bad"
                    break
                joint = int(last_fail["worst_joint"])
                if (history and history[-1]["joint"] == joint + 1
                        and last_fail["worst_deg"]
                        >= history[-1]["drift_deg"] * 0.98):
                    ctx.warn(
                        f"J{joint + 1} 上次调到 {history[-1]['after']:.3f} 后漂移"
                        f"未改善（{history[-1]['drift_deg']:.3f}° → "
                        f"{last_fail['worst_deg']:.3f}°），请确认 {param} "
                        "是否真正影响零重力漂移")
                direction = _direction_from_z(
                    last_fail["z_ref"], last_fail["z_end"], eps)
                if direction is None:
                    ctx.warn("末端 z 变化过小，无法判断上漂/下垂，"
                             "按『下垂』处理：增加补偿")
                    direction = "sag"
                before = float(values[joint])
                after = _next_comp(before, direction, step, lo, hi)
                if abs(after - before) < 1e-12:
                    ctx.warn(f"J{joint + 1} 补偿已到范围边界"
                             f"（{before:g}，[{lo:g}, {hi:g}]），无法继续调整")
                    verdict = "arm_bad"
                    break
                values[joint] = after
                _write_param(arm, item_id, values)
                attempts += 1
                history.append({
                    "round": attempts,
                    "pose": int(last_fail["pose"]),
                    "joint": joint + 1,
                    "drift_deg": last_fail["worst_deg"],
                    "direction": direction,
                    "before": round(before, 4),
                    "after": round(after, 4),
                })
                ctx.info(
                    f"第 {attempts}/{max_rounds} 次调整：P{last_fail['pose']} "
                    f"J{joint + 1} 漂移 {last_fail['worst_deg']:.3f}°"
                    f"（{direction}）→ {param}[J{joint + 1}] "
                    f"{before:.3f} → {after:.3f}")
        finally:
            restored = _restore_param(ctx, arm, item_id, param, original)

        _safe_home(ctx, arm)
        data = {
            "poses": last_results,
            "tuning": history,
            "param": param,
            "original": [round(v, 4) for v in original],
            "final_values": [round(v, 4) for v in values],
            "attempts": attempts,
            "restored": bool(restored),
        }
        if verdict == "pass":
            detail = (f"{len(poses)} 个点位均停住"
                      + (f"（{param} 调整 {attempts} 次）" if attempts else ""))
            return ctx.pass_(detail, data=data)
        fail = last_fail or {}
        return ctx.fail(
            f"机械臂状态异常，需要打回：{param} 调整 {attempts} 次后 "
            f"P{fail.get('pose', '?')} J{int(fail.get('worst_joint', 0)) + 1} "
            f"仍漂移 {float(fail.get('worst_deg', 0.0)):.3f}°"
            f"（上限 {settings['fail']:g}°）", data=data)


def _restore_param(ctx, arm, item_id, param, original):
    try:
        _write_param(arm, item_id, original)
        back = _read_param(arm, item_id)
        ok = max(abs(a - b) for a, b in zip(back, original)) <= 1e-4
        ctx.info(f"已恢复原 {param}（{'读回一致' if ok else '读回不一致'}，仅 RAM）")
        if not ok:
            ctx.warn("恢复补偿参数后读回不一致，请检查 0x26 写入")
        return bool(ok)
    except Exception as exc:                     # noqa: BLE001
        ctx.warn(f"恢复 {param} 失败：{exc.__class__.__name__}: {exc}；"
                 "参数仅 RAM，重启后回默认")
        return False


def _safe_home(ctx, arm):
    ctx.info("零重力点位测试结束，回零")
    try:
        arm.home()
        ctx.sleep(0.3)
    except Exception as exc:                     # noqa: BLE001
        ctx.warn(f"收尾回零失败：{exc.__class__.__name__}: {exc}")


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
