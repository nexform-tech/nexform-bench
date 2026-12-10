# -*- coding: utf-8 -*-
"""零重力停位（多点位）：逐点 movej → 进零重力 → 等 3 s → 测各关节变化。

协议按产线要求：

1. `movej` 到指定点位（`config/hardware.yaml` 的 `arm.zero_g_poses`）；
2. 进入零重力；
3. 保持 `hold_s`（默认 3 s），按 `sample_hz` 采样；
4. 与进入零重力后的基准比较，报每轴变化，超 `drift_fail_deg` 判失败。

变化用**位置**计算（不看上报 dq，dq 是 12-bit 量化）。每个点位的完整采样写到
`ctx.run_dir/traces/zero_g_P*.csv`。
"""

import math
import time

ITEM = {
    "id": "arm.zero_g",
    "title": "零重力停位（多点位）",
    "domain": "arm",
    "order": 50,
    "requires": ["stm32"],
    "description": "逐点 movej → 进零重力 → 等 3 s → 测各关节变化。",
    "timeout_s": 300,
    "criteria": {
        "hold_s": 3.0,            # 进零重力后保持多久
        "enter_settle_s": 0.1,    # 进入后取基准前的稳定时间
        "stop_settle_s": 0.8,     # zero_g_stop 是异步的
        "sample_hz": 50.0,
        "drift_warn_deg": 0.2,
        "drift_fail_deg": 0.5,    # 旧产线默认 0.5°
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
    speed = float(cfg.get("speed") or 0.2)
    hold = max(0.5, float(ctx.criteria("hold_s", 3.0)))
    enter_settle = max(0.0, float(ctx.criteria("enter_settle_s", 0.1)))
    stop_settle = max(0.0, float(ctx.criteria("stop_settle_s", 0.8)))
    hz = max(5.0, float(ctx.criteria("sample_hz", 50.0)))
    warn = float(ctx.criteria("drift_warn_deg", 0.2))
    fail = float(ctx.criteria("drift_fail_deg", 0.5))

    ctx.info(f"点位 {len(poses)} 个，每点零重力保持 {hold:g}s，"
             f"采样 {hz:g} Hz，判定线 {fail:g}°")
    results = []
    failures = []
    with hw.arm_session(ctx, enable=True) as arm:
        # 单独跑本项时也拦住装向错误：零重力按固件 gravity 补偿，填错会倒伏。
        reason = hw.check_gravity(ctx, arm)
        if reason:
            return ctx.fail(reason)
        for index, pose in enumerate(poses, 1):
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
                samples = []
                t0 = time.monotonic()
                while time.monotonic() - t0 < hold:
                    state = arm.get_state(refresh=False).value
                    q = list(state.q) if state is not None and state.q else None
                    if q is not None:
                        samples.append((time.monotonic() - t0, q))
                    ctx.sleep(1.0 / hz)
                q_end = samples[-1][1] if samples else hw.q_of(arm)
            ctx.sleep(stop_settle)

            delta_end = [abs(a - b) for a, b in zip(q_end, q_ref)]
            peak = [0.0] * len(q_ref)
            for _t, q in samples:
                for joint in range(min(len(q), len(peak))):
                    peak[joint] = max(peak[joint], abs(q[joint] - q_ref[joint]))
            deg_end = [math.degrees(v) for v in delta_end]
            deg_peak = [math.degrees(v) for v in peak]
            worst = max(deg_peak) if deg_peak else 0.0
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
            results.append({"pose": index,
                            "peak_deg": [round(v, 4) for v in deg_peak],
                            "end_deg": [round(v, 4) for v in deg_end],
                            "ok": ok})
            if not ok:
                failures.append(f"P{index} 最大变化 {worst:.3f}°")
                # 零重力失败通常意味着臂已经倒下（往往还带着软限位外姿态）。
                # 不要再在倒下的位姿上 movej 到下一个点：回零后停止，避免把
                # 次生超时混进真正的零重力结论。
                ctx.warn(f"[{label}] 失败，回零后停止后续点位（避免在越限位姿上继续 movej）")
                try:
                    arm.home(timeout=60.0)
                    ctx.sleep(0.3)
                except Exception as exc:         # noqa: BLE001
                    ctx.error(f"[{label}] 回零失败：{exc.__class__.__name__}: {exc}")
                break

        if failures:
            ctx.warn("零重力已有失败点位，跳过最终回零（避免在倒伏位姿上再次超时）")
        else:
            ctx.info("零重力点位测试结束，回零")
            arm.home(timeout=60.0)
        ctx.sleep(0.3)

    if failures:
        return ctx.fail("；".join(failures), data={"poses": results})
    return ctx.pass_(f"{len(poses)} 个点位均停住", data={"poses": results})


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
