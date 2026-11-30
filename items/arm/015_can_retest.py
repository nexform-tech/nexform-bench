# -*- coding: utf-8 -*-
"""整机 CAN 复测（装壳后）：用 STM32 上报的状态帧复检通信。

判据（与产线上位机 `01_CAN复测.py` 同口径）：

- 7 轴状态齐全；
- 状态帧持续刷新（`seq` 前进、帧时间戳不停止）；
- 帧刷新间隔 `rx_age` ≤ `rx_age_ms`（默认 80 ms）；
- 期间不出现故障。
"""

import time

ITEM = {
    "id": "arm.can_retest",
    "title": "CAN 复测（装壳后）",
    "domain": "arm",
    "order": 15,
    "requires": ["stm32"],
    "description": "装壳后复检通信：7 轴齐全、状态帧不停、刷新间隔达标。默认 300 s，可点停止中止。",
    "timeout_s": 420,
    "test_item": "arm.full.shelled",
    "criteria": {
        "duration_s": 300.0,     # 生产档 300 s；验证可用 --set duration_s=30
        "sample_hz": 50.0,
        "rx_age_ms": 80.0,
        "stale_s": 1.0,          # 超过这么久没有新帧就判死
        "log_every_s": 30.0,
    },
}


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过 CAN 复测")
        return ctx.pass_("fake CAN 复测")

    from _common import bench_hw as hw

    duration = float(ctx.criteria("duration_s", 300.0))
    hz = max(5.0, float(ctx.criteria("sample_hz", 50.0)))
    limit_ms = float(ctx.criteria("rx_age_ms", 80.0))
    stale_s = float(ctx.criteria("stale_s", 1.0))
    log_every = float(ctx.criteria("log_every_s", 30.0))

    ctx.info(f"参数：{duration:g}s，{hz:g} Hz 采样，rx_age ≤ {limit_ms:g} ms")
    frames = 0
    max_gap_ms = 0.0
    last_ts = None
    last_seq = None
    last_fresh = time.monotonic()
    t0 = last_fresh
    next_log = t0 + log_every

    with hw.arm_session(ctx, enable=False) as arm:
        while True:
            now = time.monotonic()
            msg = arm.get_state(refresh=False)
            state = msg.value
            if state is None:
                return ctx.fail("复测期间读不到状态帧")
            if len(state.q) != 7:
                return ctx.fail(f"只收到 {len(state.q)} 轴状态（应 7 轴）")
            if state.faulted or state.fault_axes:
                return ctx.fail(f"复测期间故障：关节 {list(state.fault_axes)}")
            ts = getattr(msg, "timestamp", None)
            if ts is not None and ts != last_ts:
                if last_ts is not None:
                    max_gap_ms = max(max_gap_ms, (ts - last_ts) * 1000.0)
                last_ts = ts
                frames += 1
                last_fresh = now
            if state.seq != last_seq:
                last_seq = state.seq
                last_fresh = now
            if now - last_fresh > stale_s:
                return ctx.fail(f"状态帧停止刷新（>{stale_s:g}s 没有新帧）")
            if max_gap_ms > limit_ms:
                return ctx.fail(f"帧刷新间隔 {max_gap_ms:.1f} ms > {limit_ms:g} ms")
            if now >= next_log:
                elapsed = now - t0
                frac = min(1.0, elapsed / duration) if duration > 0 else 0.0
                ctx.progress(frac, f"CAN 复测 {elapsed:.0f}/{duration:.0f}s，"
                                   f"{frames} 帧")
                ctx.info(f"{elapsed:6.1f}s / {frames} 帧，"
                         f"rx_age 最大 {max_gap_ms:.1f} ms")
                next_log = now + log_every
            if now - t0 >= duration:
                break
            ctx.sleep(1.0 / hz)

    elapsed = time.monotonic() - t0
    ctx.log(f"判据 7 轴齐全 → PASS", "info")
    ctx.log(f"判据 帧刷新间隔 {max_gap_ms:.1f} ms ≤ {limit_ms:g} ms → "
            f"{'PASS' if max_gap_ms <= limit_ms else 'FAIL'}",
            "info" if max_gap_ms <= limit_ms else "warn")
    ctx.info(f"复测 {elapsed:.1f}s，{frames} 帧")
    return ctx.pass_(f"{elapsed:.1f}s / {frames} 帧，rx_age 最大 {max_gap_ms:.1f} ms",
                     data={"frames": frames, "max_rx_age_ms": round(max_gap_ms, 2)})


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
