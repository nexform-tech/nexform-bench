# -*- coding: utf-8 -*-
"""整臂前置：连接、清错 + 复位、固件版本、授权、关节参数。

注意：固件 `reset()` 会顺带失能整臂（`ctrl_reset` 里 `enabled=false`）。
"""

ITEM = {
    "id": "arm.pretest",
    "title": "整臂前置：连接 / 清错复位 / 固件 / 授权",
    "domain": "arm",
    "order": 10,
    "requires": ["stm32"],
    "description": "清错 + 复位，然后只读检查固件、授权与 7 组关节参数（reset 会失能整臂）。",
    "timeout_s": 60,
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
                 f"enabled={state.enabled}，faulted={state.faulted}")
        if state.q:
            ctx.info("当前 q(rad)：" + "  ".join(f"{v:+.3f}" for v in state.q))

        ctx.info("执行清错 + 复位")
        arm.clear_faults()
        arm.reset()
        ctx.sleep(0.5)
        state = hw.state_of(arm)
        ctx.info(f"清错复位后：mode={state.mode}（{state.mode_name}），"
                 f"enabled={state.enabled}，faulted={state.faulted}")

        license_info = arm.license()
        ctx.info(f"授权：{license_info.state_name}（UID {license_info.uid_hex}）")
        if not license_info.activated:
            return ctx.fail("设备未激活（LICENSE state=0）")

        # 安装方向 = 固件的 gravity 向量（0x28 item6），零重力/重力前馈都靠它。
        # 装向填错时零重力会朝错误方向补偿：J1 这种重力中性轴也会被转起来，
        # 臂当场倒伏（真机 2026-12-09/12-10）。这里在**任何运动之前**拦下。
        reason = hw.check_gravity(ctx, arm)
        if reason:
            return ctx.fail(reason)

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
