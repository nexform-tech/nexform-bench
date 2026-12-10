# -*- coding: utf-8 -*-
"""动力学辨识：工具只负责采集/求解，参数由上位机写入固件并固化。

步骤：

1. `10_identify --go ...`：采集 + 求解，生成 `SN_*.yaml`
2. 解析 YAML，用 litearm-python 按 `litearm-tool-stm32` 的导入方式写：
   摩擦（0x26 item 9/10/11）→ 刚体 1..7（0x30）→ jm（0x33）→ commit（0x32）
3. 读回逐项比对；不一致就拒绝固化
4. `save_params()`（0x25）固化到 Flash；检查 `model.status().dirty == 0`

辨识出的 body10 / 摩擦 / jm 同时作为 `identify_params` 事件写入 `events.jsonl`，
随日志一起上传；`identify/SN_*.yaml` 由上位机在收尾时作为独立记录再传一份。
写模型与固化都要求失能，机械臂可能下垂。
"""

import math
import os
import shlex
import struct
import subprocess
import threading
from pathlib import Path

import yaml

ITEM = {
    "id": "arm.identify",
    "title": "动力学辨识（96 参数）",
    "domain": "arm",
    "order": 45,
    "requires": ["stm32"],
    "description": "辨识 96 参数，写入固件并固化到 Flash；会真实运动，写 Flash 不可逆。",
    "timeout_s": 1400,
    "criteria": {
        "cycles": 4,
        "full_inertia": True,
        "home_first": True,
        "send_hz": 200,
        "max_late_s": 0.05,
        "timeout_s": 900,
        "write_model": True,
        "write_jm": True,
        "write_friction": True,
        "readback_tol": 1e-6,
        "persist": True,
        # 写模型/固化前必须能移动到无扭矩安全位姿；没有配置就拒绝失能烧录。
        "require_safe_pose": True,
    },
}

#: 与固件 `DYN_MODEL_BODY_PARAMS` 同序。
BODY_KEYS = ("m", "cmx", "cmy", "cmz", "ixx", "ixy", "ixz", "iyy", "iyz", "izz")
JOINTS = 7
MASK_BODY = 0x0FE          # body 1..7
MASK_WRITTEN = 0x2FE       # body 1..7 + jm
FRICTION_ITEMS = (9, 10, 11)   # fv / fc0 / fc1


def _f32(value) -> float:
    return struct.unpack("<f", struct.pack("<f", float(value)))[0]


def _num(dyn: dict, key: str, where: str) -> float:
    if key not in dyn:
        raise ValueError(f"{where} 缺 dynamics_parameters.{key}")
    try:
        value = float(dyn[key])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{where}.{key} 不是数值：{dyn[key]!r}") from exc
    if not math.isfinite(value):
        raise ValueError(f"{where}.{key} 非有限：{value}")
    return value


def _load_result(path: Path):
    """解析 10_identify 的 SN YAML：7 关节 body10 / fv / fc0 / fc1 / jm。"""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    robot = ((data or {}).get("robot_group") or {}).get("robot") or []
    if not robot or not isinstance(robot[0], dict):
        raise ValueError("SN YAML 缺少 robot_group.robot[0]")
    joints = robot[0].get("joint") or []
    if len(joints) != JOINTS:
        raise ValueError(f"SN YAML 关节数 {len(joints)}，期望 {JOINTS}")

    bodies, friction, jm = [], {item: [] for item in FRICTION_ITEMS}, []
    for index, joint in enumerate(joints, 1):
        dyn = (joint or {}).get("dynamics_parameters") or {}
        where = f"joint[{index - 1}]"
        bodies.append([_num(dyn, key, where) for key in BODY_KEYS])
        friction[9].append(_num(dyn, "fv", where))
        friction[10].append(_num(dyn, "fc0", where))
        friction[11].append(_num(dyn, "fc1", where))
        jm.append(_num(dyn, "jm", where))
    return bodies, friction, jm


def _run_tool(ctx, tool_path, args, timeout: float, label: str) -> int:
    ctx.info(f"{label}：" + " ".join(shlex.quote(a) for a in args))
    proc = subprocess.Popen(
        args, cwd=str(tool_path.parent),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1)

    def _pump():
        for line in proc.stdout:
            ctx.log(line.rstrip())

    reader = threading.Thread(target=_pump, daemon=True)
    reader.start()

    def _stop(reason: str) -> None:
        ctx.warn(f"停止{label}：{reason}")
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()

    ctx.on_safety_stop(_stop)
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        ctx.error(f"{label}超时（>{timeout:g}s），已终止")
        code = -1
    finally:
        reader.join(timeout=2.0)
    return code


def _safe_pose(hw) -> list:
    """烧录前要移到的无扭矩安全位姿；未配置时拒绝失能写/固化。"""
    cfg = hw.section("identify")
    raw = cfg.get("safe_pose")
    if not raw:
        raw = hw.section("arm").get("rest")
    if not isinstance(raw, (list, tuple)) or len(raw) != 7:
        raise RuntimeError(
            "未配置 identify.safe_pose（或 arm.rest）7 个关节角：拒绝在未知"
            "位姿失能写模型/固化 Flash；请先设置并在真机上验证断开力矩约 30 s 不掉")
    try:
        pose = [float(v) for v in raw]
    except (TypeError, ValueError):
        raise RuntimeError(f"identify.safe_pose 不是数值：{raw!r}") from None
    if any(not math.isfinite(v) for v in pose):
        raise RuntimeError(f"identify.safe_pose 含非有限值：{raw!r}")
    return pose


def _write_and_persist(ctx, arm, bodies, friction, jm) -> None:
    """写 RAM、读回校验、固化 Flash。失败抛 RuntimeError。"""
    from _common import bench_hw as hw

    if int(getattr(arm, "n", 0) or 0) != JOINTS:
        raise RuntimeError(f"整臂关节数为 {arm.n}，期望 {JOINTS}")
    if not arm.model.probe():
        raise RuntimeError("固件不支持模型在线导入（0x34 探测失败）")
    status = arm.model.status().value
    if int(status.staged_mask) != 0:
        raise RuntimeError(
            f"固件有未提交的模型 staging（mask=0x{int(status.staged_mask):03X}）")

    state = hw.state_of(arm)
    if bool(ctx.criteria("require_safe_pose", True)):
        pose = _safe_pose(hw)
        if not state.enabled:
            ctx.warn("臂当前失能；先使能以移动到安全位姿")
            arm.enable()
            ctx.sleep(0.3)
            state = hw.state_of(arm)
            if not state.enabled:
                raise RuntimeError("使能失败，无法移动到安全位姿")
        speed = float(hw.section("identify").get("safe_speed") or 0.1)
        ctx.info("烧录前先移动到安全位姿：" +
                 " ".join(f"{v:+.3f}" for v in pose))
        hw.move_near(ctx, arm, pose, speed=speed, tol=0.10)
        state = hw.state_of(arm)
        if not state.enabled:
            raise RuntimeError("移动到安全位姿后臂不是使能状态，拒绝失能写/固化")
        ctx.info("已到达安全位姿")

    if state.enabled:
        ctx.warn("写模型需要失能整臂，机械臂可能下垂")
        arm.disable()
        ctx.sleep(0.3)

    write_friction = bool(ctx.criteria("write_friction", True))
    write_jm = bool(ctx.criteria("write_jm", True))

    if write_friction:
        # 与工具同一条契约：fv>=0, fc0>=0, fc1<=0；微小负值钳到 0。
        for index in range(JOINTS):
            fv, fc0, fc1 = (friction[9][index], friction[10][index],
                            friction[11][index])
            if fv < -1e-12 or fc0 < -1e-12 or fc1 > 1e-12:
                raise RuntimeError(
                    f"J{index + 1} 摩擦不满足 (fv>=0, fc0>=0, fc1<=0)："
                    f"fv={fv:g}, fc0={fc0:g}, fc1={fc1:g}")
        friction = {
            9: [max(0.0, v) for v in friction[9]],
            10: [max(0.0, v) for v in friction[10]],
            11: [min(0.0, v) for v in friction[11]],
        }
        for item in FRICTION_ITEMS:
            arm.set_ff_vec(item, friction[item])
    for index, body in enumerate(bodies, 1):
        arm.model.set_body(index, body)
    mask = MASK_BODY
    if write_jm:
        arm.model.set_jm(jm)
        mask = MASK_WRITTEN
    arm.model.commit(mask)
    ctx.info(f"模型已提交（mask=0x{mask:03X}），开始读回比对")

    tol = float(ctx.criteria("readback_tol", 1e-6))
    diffs = []
    for index, body in enumerate(bodies, 1):
        got = [float(v) for v in arm.model.get_body(index).value]
        for key, want, have in zip(BODY_KEYS, body, got):
            if abs(_f32(want) - have) > tol:
                diffs.append(f"body{index}.{key}: {want!r} → {have!r}")
    if write_jm:
        got = [float(v) for v in arm.model.get_jm().value]
        for index, (want, have) in enumerate(zip(jm, got), 1):
            if abs(_f32(want) - have) > tol:
                diffs.append(f"jm{index}: {want!r} → {have!r}")
    if write_friction:
        for item in FRICTION_ITEMS:
            got = [float(v) for v in arm.get_ff_vec(item).value]
            for index, (want, have) in enumerate(zip(friction[item], got), 1):
                if abs(_f32(want) - have) > tol:
                    diffs.append(f"item{item}[{index}]: {want!r} → {have!r}")
    if diffs:
        raise RuntimeError("读回不一致，拒绝固化：" + "；".join(diffs[:6]))

    if not ctx.criteria("persist", True):
        return
    ctx.info("读回校验通过，执行 save_params()（0x25）固化到 Flash")
    arm.save_params()
    ctx.sleep(0.5)
    status = arm.model.status().value
    ctx.info(f"固化后 model status：override={status.override} dirty={status.dirty}")
    if int(status.dirty) != 0:
        raise RuntimeError("固化后 dirty 仍为 1，Flash 可能未落盘")


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过动力学辨识")
        return ctx.pass_("fake 动力学辨识")

    from _common import bench_hw as hw

    tool = str(hw.section("identify").get("tool") or "").strip()
    if not tool:
        return ctx.skip("未配置 identify.tool")
    tool_path = Path(tool).expanduser()
    if not tool_path.is_absolute():
        tool_path = Path(hw.ROOT) / tool_path
    if not tool_path.is_file() or not os.access(tool_path, os.X_OK):
        return ctx.fail(f"辨识工具不可执行：{tool_path}")
    if ctx.run_dir is None:
        return ctx.fail("没有运行目录，无法保存辨识结果")

    # ⚠ 必须是绝对路径：工具子进程的 cwd 是 items/arm/，相对路径会被它写到
    # 自己目录下，而上位机随后在 run_dir 里 glob → 误报"没有生成 SN_*.yaml"。
    out_dir = (Path(ctx.run_dir) / "identify").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    port = str(hw.section("arm").get("port") or "").strip()

    # 0. 辨识工具要求空载：先把固件 payload 置 0。
    #    固件里可能还留着上一次测试/产线的非零 payload；工具会直接
    #    报 "payload mass is non-zero; identification assumes an empty arm"。
    #    这里不走 end_effector 配置（那会把工具需要的空载又写回去）。
    with hw.arm_session(ctx, enable=False, apply_ee_payload=False) as arm:
        ctx.info("辨识要求空载：把固件 payload 置 0（m=0, com=0）")
        arm.set_payload(0.0, (0.0, 0.0, 0.0))
        try:
            mass = float(arm.get_ff_scalar(4, 0).value)
            ctx.info(f"payload mass 读回：{mass:g} kg")
            if abs(mass) > 1e-9:
                return ctx.fail(f"payload 未清零（读回 {mass:g} kg）")
        except Exception as exc:                 # noqa: BLE001
            ctx.warn(f"payload 读回失败（继续，工具会自己判）：{exc}")
    ctx.sleep(0.3)

    # 1. 采集 + 求解
    args = [str(tool_path), "--go", "--cycles",
            str(int(ctx.criteria("cycles", 4))),
            "--output", str(out_dir),
            "--send-hz", str(int(ctx.criteria("send_hz", 200))),
            "--max-late", str(float(ctx.criteria("max_late_s", 0.05)))]
    if ctx.criteria("full_inertia", True):
        args.append("--full-inertia")
    if ctx.criteria("home_first", True):
        args.append("--home-first")
    if port:
        args += ["--port", port]
    # 工具随测试项放在同一目录：显式传 examples/，不依赖构建时的绝对路径。
    # ⚠ `--fixed-model` 与 `--full-inertia` 互斥：全 96 参数辨识只传 SN 模板，
    #   固定惯性（只解摩擦）才传 --fixed-model。
    coeffs = tool_path.parent / "examples" / "fourier_coeffs_default.txt"
    sn_template = tool_path.parent / "examples" / "SN.yaml"
    if coeffs.is_file():
        args += ["--coeffs", str(coeffs)]
    if sn_template.is_file():
        if ctx.criteria("full_inertia", True):
            args += ["--sn-template", str(sn_template)]
        else:
            args += ["--fixed-model", str(sn_template)]

    code = _run_tool(ctx, tool_path, args,
                     float(ctx.criteria("timeout_s", 900)), "辨识")
    results = sorted(out_dir.glob("SN_*.yaml"))
    if code != 0:
        return ctx.fail(f"辨识工具退出码 {code}")
    if not results:
        return ctx.fail(f"辨识工具没有生成 SN_*.yaml：{out_dir}")
    result = results[-1]
    ctx.info(f"辨识结果：{result}")

    # 2. 解析并写进日志（随 events.jsonl 一起上传）
    try:
        bodies, friction, jm = _load_result(result)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return ctx.fail(f"解析辨识结果失败：{exc}")
    ctx.emit_event(
        "identify_params",
        result=result.name,
        bodies=bodies,
        friction={"fv": friction[9], "fc0": friction[10], "fc1": friction[11]},
        jm=jm)

    # 3. 写固件 + 固化
    written = persisted = False
    if ctx.criteria("write_model", True):
        with hw.arm_session(ctx, enable=False) as arm:
            try:
                _write_and_persist(ctx, arm, bodies, friction, jm)
            except Exception as exc:                 # noqa: BLE001
                return ctx.fail(str(exc))
        written = True
        persisted = bool(ctx.criteria("persist", True))

    if not written:
        detail = f"动力学辨识完成（{result.name}，未写固件）"
    elif persisted:
        detail = f"动力学辨识完成并固化 Flash（{result.name}）"
    else:
        detail = f"动力学辨识完成并写入固件 RAM（{result.name}，未固化 Flash）"
    return ctx.pass_(detail, data={"result": str(result),
                                   "model_written": written,
                                   "persisted": persisted})


if __name__ == "__main__":
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
