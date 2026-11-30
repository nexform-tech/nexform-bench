# -*- coding: utf-8 -*-
"""LiteGrip 夹爪开合：满行程开 → 关，重复 N 次，记录行程与堵转。"""

ITEM = {
    "id": "ee.gripper_cycles",
    "title": "夹爪开合循环",
    "domain": "end_effector",
    "order": 10,
    "requires": ["gripper"],
    "description": "LiteGrip 满行程开/关 N 次，记录实际行程。",
    "timeout_s": 180,
    "test_item": "end_effector.gripper",
    "criteria": {
        "cycles": 5,
        # 0 = 只记录行程不判阈值；真机标定后填。
        "min_stroke_mm": 0.0,
    },
}


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过夹爪动作")
        return ctx.pass_("fake 夹爪")

    from _common import bench_hw as hw

    cfg = hw.section("gripper")
    stroke = float(cfg.get("test_stroke_mm") or 85.452)
    speed = float(cfg.get("speed_mm_s") or 40.0)
    cycles = int(ctx.criteria("cycles", cfg.get("cycles") or 5))
    min_stroke = float(ctx.criteria("min_stroke_mm", 0.0))

    if not ctx.confirm("夹爪会开合，确认手指不在夹爪行程内？", default=True):
        return ctx.fail("操作员取消夹爪动作")

    records = []
    with hw.gripper_session(ctx) as gripper:
        for index in range(cycles):
            opened = gripper.goto(stroke, duration=max(0.2, stroke / max(speed, 1e-3)))
            closed = gripper.close(speed)
            actual = float(opened.state.position_mm) - float(closed.state.position_mm)
            ok = bool(opened.ok and closed.ok)
            records.append({"index": index + 1, "ok": ok, "stroke_mm": actual})
            ctx.info(f"第 {index + 1}/{cycles} 次：行程 {actual:.2f} mm，"
                     f"开={opened.ok} 关={closed.ok}")
            if not ok:
                return ctx.fail(f"第 {index + 1} 次开合失败",
                                data={"cycles": records})
            if min_stroke > 0:
                ctx.log(f"判据 行程 {actual:.2f} mm ≥ {min_stroke:g} mm → "
                        f"{'PASS' if actual >= min_stroke else 'FAIL'}",
                        "info" if actual >= min_stroke else "warn")
            if min_stroke > 0 and actual < min_stroke:
                return ctx.fail(f"第 {index + 1} 次实际行程 {actual:.2f} mm "
                                f"< {min_stroke:g} mm", data={"cycles": records})
            ctx.progress((index + 1) / cycles)
    return ctx.pass_(f"{cycles} 次开合完成", data={"cycles": records})


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
