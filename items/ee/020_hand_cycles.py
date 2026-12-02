# -*- coding: utf-8 -*-
"""灵巧手（L6/O6）握拳 / 张开循环。

顺序按真机验证过的做法：握拳时四指先动、拇指延迟再收；张开时拇指先动。
六个关节同时下发会让拇指与四指互相顶住，看起来像"没动"。
"""


ITEM = {
    "id": "ee.hand_cycles",
    "title": "灵巧手开合循环",
    "domain": "end_effector",
    "order": 20,
    "requires": ["hand"],
    "description": "L6/O6 握拳→张开 N 次，记录每次角度快照。",
    "timeout_s": 180,
    "test_item": "end_effector.hand",
    "criteria": {"cycles": 5},
}


def _angles(hand):
    snapshot = hand.angle.get_snapshot()
    return [float(v) for v in snapshot.angles.to_list()] if snapshot else []


def _grasp(ctx, hand, target, *, thumb_first, delay_s, move_s):
    current = _angles(hand)
    if len(current) != len(target):
        current = list(target)
    if thumb_first:
        hand.angle.set_angles(target[0:2] + current[2:])
        ctx.sleep(delay_s)
        hand.angle.set_angles(target)
    else:
        hand.angle.set_angles(current[0:2] + target[2:])
        ctx.sleep(delay_s)
        hand.angle.set_angles(target)
    ctx.sleep(move_s)


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过灵巧手动作")
        return ctx.pass_("fake 灵巧手")

    from _common import bench_hw as hw

    cfg = hw.section("hand")
    fist = [float(v) for v in (cfg.get("fist_pose") or [])]
    opened = [float(v) for v in (cfg.get("open_pose") or [])]
    if len(fist) != 6 or len(opened) != 6:
        ctx.skip("config/hardware.yaml 未配置 hand.fist_pose / open_pose（各 6 个角度）")
    move_s = float(cfg.get("move_s") or 1.5)
    thumb_delay = float(cfg.get("thumb_delay_s") or 0.5)
    cycles = int(ctx.criteria("cycles", cfg.get("cycles") or 5))

    if not ctx.confirm("灵巧手会握拳/张开，确认手指不在手内？", default=True):
        return ctx.fail("操作员取消灵巧手动作")

    records = []
    with hw.hand_session(ctx) as hand:
        for index in range(cycles):
            _grasp(ctx, hand, opened, thumb_first=True, delay_s=0.0, move_s=move_s)
            _grasp(ctx, hand, fist, thumb_first=False,
                   delay_s=thumb_delay, move_s=move_s)
            fist_angles = _angles(hand)
            _grasp(ctx, hand, opened, thumb_first=True, delay_s=0.0, move_s=move_s)
            open_angles = _angles(hand)
            records.append({"index": index + 1, "fist": fist_angles,
                            "open": open_angles})
            ctx.info(f"第 {index + 1}/{cycles} 次：握拳 {fist_angles} → 张开 {open_angles}")
            if not fist_angles or not open_angles:
                return ctx.fail("读不到灵巧手角度（快照为空）",
                                data={"cycles": records})
            ctx.log(f"判据 sum(张开) {sum(open_angles):.0f} > "
                    f"sum(握拳) {sum(fist_angles):.0f} → "
                    f"{'PASS' if sum(open_angles) > sum(fist_angles) else 'FAIL'}",
                    "info" if sum(open_angles) > sum(fist_angles) else "warn")
            if sum(open_angles) <= sum(fist_angles):
                return ctx.fail("握拳/张开角度没有按预期变化",
                                data={"cycles": records})
            ctx.progress((index + 1) / cycles)
    return ctx.pass_(f"{cycles} 次开合完成", data={"cycles": records})


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
