# -*- coding: utf-8 -*-
"""整臂回零：回到 URDF 零位，检查每轴到位偏差。

回零方式：

- 当前位形**在软限位内**：用 `movej([0]*7)` 回零，速度取判据 `speed`
  （0 = `config/hardware.yaml` 的 `arm.speed`）。这是常规路径，比固件
  `home()` 里写死的 0.10 更快。
- 当前位形**在软限位外**（例如失能后漂出限位）：退回固件 `home()`。固件明确
  允许从越限/贴端起步，`movej` 不保证；慢一点但不会拒绝。

到位等待上限由判据 `timeout_s` 控制（SDK 默认只有 15 s，长行程会误判超时）。
"""
import math

ITEM = {
    "id": "arm.home",
    "title": "整臂回零",
    "domain": "arm",
    "order": 20,
    "requires": ["stm32"],
    "description": "回 URDF 零位：限内用 movej（速度可调），限外用固件 home()。",
    "timeout_s": 300,
    "criteria": {
        "warn_deg": 0.5,        # 只告警
        "fail_deg": 2.0,        # 不通过
        "speed": 0.0,           # 0 = 用 hardware.yaml 的 arm.speed
        "timeout_s": 120.0,     # 等到位上限（SDK 默认 15 s）
        "settle_s": 0.3,
    },
}


def _soft_limits(arm, n):
    """固件软限位；读不到退回协议常量（两者应一致）。"""
    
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


def _inside(q, q_min, q_max) -> bool:
    return all(q_min[i] <= q[i] <= q_max[i] for i in range(len(q)))


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过回零")
        return ctx.pass_("fake 回零")

    from _common import bench_hw as hw

    timeout = float(ctx.criteria("timeout_s", 120.0))
    settle = float(ctx.criteria("settle_s", 0.3))

    with hw.arm_session(ctx, enable=True) as arm:
        # _arrive（movej/home 共用）按这个上限等到位；SDK 默认 15 s。
        arm.move_timeout = timeout

        q0 = hw.q_of(arm)
        n = len(q0)
        if n != 7:
            return ctx.fail(f"本项只支持 7 轴整臂（读到 n={n}）")
        speed = float(ctx.criteria("speed", 0.0) or 0.0)
        if speed <= 0:
            speed = float(hw.section("arm").get("speed") or 0.2)
        speed = max(0.05, min(1.0, speed))
        q_min, q_max = _soft_limits(arm, n)

        ctx.info("开始回零")
        if _inside(q0, q_min, q_max):
            ctx.info(f"movej 回零：speed={speed:g}，等到位上限 {timeout:g}s")
            try:
                arm.movej([0.0] * n, speed=speed)
            except Exception as exc:             # noqa: BLE001 —— 退回固件 home
                ctx.warn(f"movej 回零失败（{exc.__class__.__name__}: {exc}）；"
                         "退回固件 home()")
                arm.home(timeout=timeout)
        else:
            ctx.warn("当前位形在软限位外，使用固件 home()（允许越限起步）")
            arm.home(timeout=timeout)

        ctx.sleep(settle)
        # 到位后再读一帧确认稳定。
        q = hw.q_of(arm)
        degrees = [abs(v) * 180.0 / math.pi for v in q]
        worst = max(degrees)
        ctx.info("每轴 |q|(°)：" + "  ".join(f"{v:.3f}" for v in degrees))
        fail = float(ctx.criteria("fail_deg", 2.0))
        warn = float(ctx.criteria("warn_deg", 0.5))
        ctx.log(f"判据 最大|q| {worst:.3f}° ≤ {fail:g}° → "
                f"{'PASS' if worst < fail else 'FAIL'}",
                "info" if worst < fail else "warn")
        ctx.log(f"告警线 {warn:g}° → "
                f"{'未触发' if worst < warn else '触发（不判失败）'}", "info")
        if worst >= fail:
            return ctx.fail(f"最大回零偏差 {worst:.3f}° 超过上限")
        if worst >= warn:
            ctx.warn(f"最大回零偏差 {worst:.3f}° 偏大（未判失败）")
        return ctx.pass_(f"最大回零偏差 {worst:.3f}°", data={"max_deg": worst})


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))

#: 固件软限位（rad）；读不到 0x24 时回退到这里。
FW_QMIN = (-2.809547, -1.727547, -2.809547, -3.071547,
           -2.809547, -1.553547, -1.553547)
FW_QMAX = (2.809547, 1.727547, 2.809547, 0.017547,
           2.809547, 1.553547, 1.553547)
