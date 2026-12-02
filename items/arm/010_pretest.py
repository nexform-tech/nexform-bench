# -*- coding: utf-8 -*-
"""整臂前置：连接、固件版本、授权、关节参数读数。只读，不使能、不动作。"""

ITEM = {
    "id": "arm.pretest",
    "title": "整臂前置：连接 / 固件 / 授权",
    "domain": "arm",
    "order": 10,
    "requires": ["stm32"],
    "description": "只读检查：固件版本、授权状态、7 组关节参数。",
    "timeout_s": 60,
    "test_item": "arm.pre_test",
}


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过硬件连接")
        return ctx.pass_("fake 前置检查")

    from _common import bench_hw as hw

    with hw.arm_session(ctx, enable=False) as arm:
        ctx.info(f"固件：{arm.firmware}；关节数：{arm.n}")
        if int(arm.n) != 7:
            return ctx.fail(f"关节数为 {arm.n}，期望 7")

        state = hw.state_of(arm)
        ctx.info(f"当前状态：mode={state.mode}（{state.mode_name}），"
                 f"enabled={state.enabled}")
        if state.q:
            ctx.info("当前 q(rad)：" + "  ".join(f"{v:+.3f}" for v in state.q))

        license_info = arm.license()
        ctx.info(f"授权：{license_info.state_name}（UID {license_info.uid_hex}）")
        if not license_info.activated:
            return ctx.fail("设备未激活（LICENSE state=0）")

        params = arm.params.all_joint_params()
        if len(params) != 7:
            return ctx.fail(f"关节参数只读到 {len(params)} 组，期望 7 组")
        for index, param in enumerate(params, 1):
            ctx.info(f"J{index}: kp={param.kp:.3f} kd={param.kd:.3f} "
                     f"tau_max={param.tau_max:.2f}")
            if param.kp <= 0 or param.kd < 0:
                return ctx.fail(f"J{index} 关节参数异常")

    return ctx.pass_("前置检查完成")


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
