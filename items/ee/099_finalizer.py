# -*- coding: utf-8 -*-
"""末端收尾：按本工位末端类型（gripper / hand）把末端打开，然后断开。

夹爪 `disconnect()` 默认会失能——夹爪没有重力下坠风险，这是安全的收尾。
灵巧手只停止下发并关链，不主动锁死。
"""

ITEM = {
    "id": "ee.finalizer",
    "title": "末端收尾：打开并断开",
    "domain": "end_effector",
    "order": 991,
    "description": "夹爪打开后断开；灵巧手回到张开位后关链路。",
    "timeout_s": 120,
}


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过末端收尾")
        return ctx.pass_("fake 末端收尾")

    from _common import bench_hw as hw

    kind = str(hw.section("end_effector").get("kind") or "gripper").lower()
    if kind == "hand":
        cfg = hw.section("hand")
        opened = [float(v) for v in (cfg.get("open_pose") or [])]
        if len(opened) != 6:
            ctx.skip("config/hardware.yaml 未配置 hand.open_pose")
        with hw.hand_session(ctx) as hand:
            hand.angle.set_angles(opened)
            ctx.sleep(float(cfg.get("move_s") or 1.5))
        return ctx.pass_("灵巧手已张开并断开")

    cfg = hw.section("gripper")
    speed = float(cfg.get("speed_mm_s") or 40.0)
    with hw.gripper_session(ctx) as gripper:
        result = gripper.open(speed)
        ctx.info(f"夹爪打开：ok={result.ok}")
    return ctx.pass_("夹爪已打开并断开")


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
