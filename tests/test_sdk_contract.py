# -*- coding: utf-8 -*-
"""用真实 SDK 源码核对测试项骨架调用到的接口。

不需要硬件：只导入模块、构造不碰设备的对象、检查方法/属性存在。
SDK 没装时跳过；联调时这样跑：

    NEXFORM_BENCH_SDK_PATHS=\
/home/llx/litearm-production-host/sdk/litearm-python/src:\
/home/llx/litearm-production-host/sdk/litegrip-python/src:\
/home/llx/litearm-production-host/sdk/linkerbot-python-sdk/src \
    pytest tests/test_sdk_contract.py -q
"""
from __future__ import annotations

import inspect
import sys
from pathlib import Path

import pytest

ITEMS = Path(__file__).resolve().parents[1] / "items"
if str(ITEMS) not in sys.path:
    sys.path.insert(0, str(ITEMS))

from _common import bench_hw as hw  # noqa: E402


def _available() -> bool:
    hw.ensure_sdk_paths()
    if not hw.sdk_paths():
        return False
    try:
        import litearm
        import litegrip
        import litegrip.can
        hw.verify_origin(litearm, "litearm")
        hw.verify_origin(litegrip, "litegrip")
        hw.verify_origin(litegrip.can, "litegrip.can")
        hw._hand_root()
    except (ImportError, RuntimeError):
        return False
    return True


pytestmark = pytest.mark.skipif(
    not _available(), reason="SDK 未安装（配置 sdk_paths 或 NEXFORM_BENCH_SDK_PATHS）")


def test_arm_surface():
    import litearm
    import litearm.params as params
    import litearm.state as state

    arm = litearm.Arm(port="/dev/null")          # 只构造，不 connect
    for name in ("connect", "close", "enable", "disable", "emergency_stop",
                 "home", "park", "movej", "zero_g", "get_status_now",
                 "license", "reset", "clear_faults"):
        assert callable(getattr(arm, name)), f"Arm.{name} 应为方法"
    # params/model/log/diag 在真实 SDK 里是属性，不是方法；
    # 调成 arm.params() 会在真机上直接 TypeError。
    assert isinstance(inspect.getattr_static(litearm.Arm, "params"), property)
    assert not callable(inspect.getattr_static(litearm.Arm, "params"))
    assert hasattr(arm, "params")
    assert hasattr(arm, "firmware") and hasattr(arm, "n")

    for name in ("q", "dq", "mode", "mode_name", "faulted", "enabled"):
        assert hasattr(state.RobotState, name), f"RobotState 缺 {name}"
    for name in ("state_name", "uid_hex", "activated"):
        assert hasattr(litearm.LicenseInfo, name), f"LicenseInfo 缺 {name}"

    param = params.JointParam(0, 1.0, 2.0, 3.0, -1.0, 1.0)
    for name in ("kp", "kd", "tau_max", "q_min", "q_max"):
        assert hasattr(param, name), f"JointParam 缺 {name}"
    assert hasattr(params.JointParams, "all_joint_params")


def test_gripper_surface():
    from litegrip import LiteGrip

    gripper = LiteGrip(channel="can0", can_id=8)  # 只构造，不 connect
    for name in ("connect", "load_calibration", "enable", "stop",
                 "disconnect", "goto", "close", "open"):
        assert hasattr(gripper, name), f"LiteGrip 缺 {name}"
    assert hasattr(gripper.config, "calibrated")


def test_motor_can_surface():
    import litegrip.can as can
    from litegrip.can.motor import MotorParams, MotorState

    transport = can.CanTransport("can0")         # 只构造，不 open
    controller = can.MotorController(transport)
    for name in ("add_motor", "poll", "enable", "disable", "control_mit",
                 "read_param", "close"):
        assert hasattr(controller, name), f"MotorController 缺 {name}"
    assert hasattr(can.MotorType, "DM4310")

    motor = MotorState(MotorParams())
    for name in ("can_id", "mst_id", "motor_type", "position", "error",
                 "t_mos", "t_coil"):
        assert hasattr(motor, name), f"MotorState 缺 {name}"


def test_hand_class_loads_without_top_level_deps():
    cls = hw._load_hand_class("l6", "L6")
    assert cls.__name__ == "L6"
    assert hw._load_hand_class("l6", "L6") is cls     # 幂等
