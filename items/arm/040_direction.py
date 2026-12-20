# -*- coding: utf-8 -*-
"""方向检查：逐关节小步点动，停稳后弹窗由操作员目视确认机械运动方向。

实现参照 ``litearm-test-host`` 的关节方向检测（``hw/dir_check.py`` +
``delivery/executors/motion.py::run_joint_direction``），不再使用 DXL360S
蓝牙水平仪或末端 IMU：

1. 记录当前位形 ``q0``；
2. 逐关节：先回 ``q0``，只给该关节推一步（默认 +20°，速度 0.05），等整臂停稳；
3. 量编码器位移 Δ（用于「几乎没动 / 带动别的关节」辅助判据）；
4. **弹窗由操作员目视确认**该关节的机械运动方向是否与指令一致：
   方向正确 / 装反 / 重新检测该关节 / 中止检测；
5. 7 个关节全部确认后回 ``q0``，保持使能（不失能）。

为什么由人判：编码器 Δ 的符号对，不代表机械连杆真往那个方向动（装反可能
出在传动链，不在编码器），所以方向这一票由人投。编码器仍检查「几乎没动」
与「串扰」，避免人误点「方向正确」放过没动的关节。
"""
import math
import tempfile
import threading
import time
from pathlib import Path

ITEM = {
    "id": "arm.direction",
    "title": "方向检查",
    "domain": "arm",
    "order": 40,
    "requires": ["stm32"],
    "description": "逐关节下发 +步长，停稳后弹窗人工目视确认机械运动方向；"
                   "编码器辅助检查没动与串扰。",
    "timeout_s": 1800,
    "criteria": {
        "step_deg": 20.0,           # 单步幅度：够大，肉眼看得清
        "speed": 0.0,               # 0 = 用 hardware.yaml 的 arm.speed（界面「运动速度」）
        "settle_eps_rad": 0.003,    # 连续若干帧全臂位移小于它 = 停稳
        "settle_frames": 4,
        "settle_timeout_s": 5.0,
        "home_eps_rad": 0.02,       # 离 q0 多近算「已回起点」（容纳重力静差）
        "home_retry_max": 3,
        "min_travel_ratio": 0.5,    # 实测位移 < 指令位移此比例 = 几乎没动
        "crosstalk_tol_deg": 2.0,   # 非目标关节位移超过它 = 串扰
    },
}


def _limits(arm, n):
    """优先读固件软限位；读不到退回协议常量（两者应一致）。"""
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


def _q(arm, timeout=0.3):
    from _common import bench_hw as hw

    return hw.q_of(arm, timeout=timeout)


def _wait_settled(ctx, arm, n, *, eps=0.003, frames=4, timeout=5.0):
    """等实测位形稳定；返回最后读到的 q。"""
    prev = _q(arm)
    if len(prev) != n:
        return prev
    stable = 0
    deadline = timeout
    while deadline > 0:
        ctx.sleep(0.05)
        deadline -= 0.05
        cur = _q(arm)
        if len(cur) != n:
            return cur
        if max(abs(a - b) for a, b in zip(cur, prev)) <= eps:
            stable += 1
            if stable >= frames:
                return cur
        else:
            stable = 0
        prev = cur
    return prev


def _ensure_ready(ctx, arm):
    from _common import bench_hw as hw

    state = hw.state_of(arm)
    errs = [int(getattr(j, "err", 0) or 0) for j in (state.joints or [])]
    if state.faulted or any(code >= 2 for code in errs):
        raise RuntimeError(f"整臂有故障：err={errs}，先复位/排查")
    if not state.enabled:
        arm.enable()
        ctx.sleep(0.3)
        state = hw.state_of(arm)
        if not state.enabled:
            raise RuntimeError("使能未生效")
        errs = [int(getattr(j, "err", 0) or 0) for j in (state.joints or [])]
        if any(code >= 2 for code in errs):
            raise RuntimeError(f"使能后仍报故障：err={errs}")
    return state


def _drive(ctx, arm, target, *, speed, on_pose=None, interval=0.15):
    """把阻塞 movej 放后台线程，主线程轮询实测 q 实时刷新模型。

    返回 movej 的异常（成功返回 None）。用 ``get_state(refresh=False)`` 读
    缓存状态，不碰串口，避免和运动中的写线程抢链路。
    """
    box = {}

    def worker():
        try:
            arm.movej([float(v) for v in target], speed=speed)
        except Exception as exc:                 # noqa: BLE001
            box["exc"] = exc

    th = threading.Thread(target=worker, daemon=True)
    th.start()
    last = 0.0
    try:
        while th.is_alive():
            ctx.check_abort()
            now = time.monotonic()
            if on_pose is not None and now - last >= interval:
                try:
                    st = arm.get_state(refresh=False, timeout=0.05).value
                    q = ([float(v) for v in st.q]
                         if st is not None and st.q else None)
                except Exception:                # noqa: BLE001
                    q = None
                if q:
                    on_pose(q)
                last = now
            ctx.sleep(0.03)
    finally:
        th.join(timeout=2.0)
    return box.get("exc")


def _return_home(ctx, arm, q0, *, speed, n, home_eps, retry_max,
                 settle_eps, settle_frames, settle_timeout, on_pose=None):
    """回起点 q0；到不了就重试，超过上限返回 False。"""
    for attempt in range(1, retry_max + 1):
        cur = _q(arm)
        if (len(cur) == n
                and max(abs(a - b) for a, b in zip(cur, q0)) <= home_eps):
            return True
        ctx.info(f"回起点（第 {attempt}/{retry_max} 次）…")
        exc = _drive(ctx, arm, q0, speed=speed, on_pose=on_pose)
        if exc is not None:
            if type(exc).__name__ != "MotionTimeoutError":
                raise exc
            ctx.warn(f"回起点 movej 未在到位判据内返回：{exc}")
        cur = _wait_settled(ctx, arm, n, eps=settle_eps,
                            frames=settle_frames, timeout=settle_timeout)
        if (len(cur) == n
                and max(abs(a - b) for a, b in zip(cur, q0)) <= home_eps):
            return True
    return False


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过方向检查")
        return ctx.pass_("fake 方向检查")

    from _common import bench_hw as hw

    step_deg = float(ctx.criteria("step_deg", 20.0))
    step = math.radians(step_deg)
    speed = float(ctx.criteria("speed", 0.0) or 0.0)
    if speed <= 0.0:
        speed = float(hw.section("arm").get("speed") or 0.2)
    speed = min(1.0, max(0.05, speed))
    settle_eps = float(ctx.criteria("settle_eps_rad", 0.003))
    settle_frames = int(ctx.criteria("settle_frames", 4))
    settle_timeout = float(ctx.criteria("settle_timeout_s", 5.0))
    home_eps = float(ctx.criteria("home_eps_rad", 0.02))
    home_retry_max = int(ctx.criteria("home_retry_max", 3))
    tol = math.radians(float(ctx.criteria("crosstalk_tol_deg", 2.0)))
    min_ratio = float(ctx.criteria("min_travel_ratio", 0.5))

    renderer = None
    render_failed = False

    def render_expected(q_target, tag):
        """按指令姿态渲染 URDF 模型图；渲染不可用时返回空串（纯文字弹窗）。"""
        nonlocal renderer, render_failed
        if render_failed:
            return ""
        try:
            if renderer is None:
                from _common.urdf_view import ArmRenderer
                renderer = ArmRenderer()
            base = ((ctx.run_dir / "traces") if ctx.run_dir
                    else Path(tempfile.gettempdir()))
            out = base / f"direction_{tag}.png"
            renderer.render_to(q_target, out)
            return str(out)
        except Exception as exc:                 # noqa: BLE001
            render_failed = True
            ctx.warn(f"URDF 模型图渲染失败（{exc.__class__.__name__}: {exc}），"
                     "改为纯文字确认")
            return ""

    with hw.arm_session(ctx, enable=True) as arm:
        hw.ensure_inside_limits(ctx, arm)
        state = _ensure_ready(ctx, arm)
        q_now = list(getattr(state, "q", None) or [])
        n = int(getattr(state, "n", 0) or len(q_now))
        if n != 7 or len(q_now) < n:
            return ctx.fail(f"本项只支持 7 轴整臂（读到 n={n}，"
                            f"q={len(q_now)}）")
        q0 = [float(v) for v in q_now[:n]]
        q_min, q_max = _limits(arm, n)

        uid_info = {}
        try:
            info = arm.license(timeout=2.0)
            uid_info = {"uid": str(info.uid_hex),
                        "state": int(info.state),
                        "activated": bool(info.activated)}
            ctx.info(f"板子 UID：{info.uid_hex}（state={info.state}，"
                     f"{'已激活' if info.activated else '未激活'}）")
        except Exception as exc:             # noqa: BLE001 —— UID 只是附加信息
            ctx.warn(f"读取板子 UID 失败：{exc.__class__.__name__}: {exc}")

        ctx.info(f"方向检查：步长 {step_deg:g}°，速度 {speed:.2f}；"
                 "每个关节停稳后弹窗，由操作员目视确认机械运动方向")
        home_image = render_expected(q0, "home")
        if home_image:
            ctx.emit_event(
                "direction_model", action="show", image=home_image,
                text="方向检查：初始姿态（起点 q0）",
                choices=["方向正确", "装反", "重新检测该关节", "中止检测"],
                default="方向正确")

        rows = []
        aborted = False
        for index in range(n):
            target, delta = plan_step(index, q0, step, q_min, q_max)
            if abs(float(delta)) < 1e-9:
                ctx.error(f"J{index + 1} 两边余地都不足 {MIN_STEP_DEG:g}°，"
                          "无法判定")
                rows.append({"joint": index + 1, "ok": False,
                             "status": "skipped", "text": "已到限位，跳过",
                             "encoder": "已到限位，跳过",
                             "manual": "", "cmd_deg": 0.0, "real_deg": None})
                continue
            if abs(float(delta)) < step - 1e-6:
                ctx.warn(f"J{index + 1} 靠近限位，本次只推 "
                         f"{math.degrees(abs(delta)):.1f}°")

            retries = 0
            while True:
                if home_image:
                    ctx.emit_event(
                        "direction_model", action="update",
                        image=home_image,
                        text=f"J{index + 1}：回到起点（实时位姿）")

                def _on_home_pose(q_cur, _i=index):
                    img = render_expected(q_cur, "live")
                    if img:
                        ctx.emit_event(
                            "direction_model", action="update", image=img,
                            text=f"J{_i + 1}：回起点（实时位姿）")

                if not _return_home(
                        ctx, arm, q0, speed=speed, n=n, home_eps=home_eps,
                        retry_max=home_retry_max, settle_eps=settle_eps,
                        settle_frames=settle_frames,
                        settle_timeout=settle_timeout,
                        on_pose=_on_home_pose):
                    ctx.error(f"J{index + 1} 回不到起点：多次尝试后臂仍未回到"
                              "起点姿态，检测中止 —— 检查该关节是否卡住 / "
                              "顶限位 / 臂已停（未使能 / 故障）")
                    rows.append({"joint": index + 1, "ok": False,
                                 "status": "home_failed",
                                 "text": "回不到起点（检测中止）",
                                 "encoder": "", "manual": "",
                                 "cmd_deg": 0.0, "real_deg": None})
                    aborted = True
                    break

                before = _wait_settled(ctx, arm, n, eps=settle_eps,
                                       frames=settle_frames,
                                       timeout=settle_timeout)
                if len(before) != n:
                    ctx.emit_event("direction_model", action="close")
                    if renderer is not None:
                        renderer.close()
                    return ctx.fail(f"J{index + 1} 读不到位形")
                def _on_step_pose(q_cur, _i=index, _delta=delta):
                    img = render_expected(q_cur, "live")
                    if img:
                        ctx.emit_event(
                            "direction_model", action="update", image=img,
                            joint=_i + 1,
                            text=(f"J{_i + 1} 运动中（实时位姿，指令 "
                                  f"{math.degrees(_delta):+.1f}°）"))

                ctx.info(f"J{index + 1}：推 {math.degrees(delta):+.1f}°"
                         f"（速度 {speed:.2f}）")
                exc = _drive(ctx, arm, target, speed=speed,
                             on_pose=_on_step_pose)
                if exc is not None:
                    # 本臂在部分位姿有 3~4° 的静态保持误差，SDK 的 movej 到位
                    # 判据（0.03 rad）会超时；只要实测确实走过了，就按实测
                    # 位形继续判定，不把「控制静差」误报成「方向检查失败」。
                    if type(exc).__name__ != "MotionTimeoutError":
                        raise exc
                    ctx.warn(f"J{index + 1} movej 未在到位判据内返回（{exc}），"
                             "按实测位形判定")
                after = _wait_settled(ctx, arm, n, eps=settle_eps,
                                      frames=settle_frames,
                                      timeout=settle_timeout)
                if len(after) != n:
                    ctx.emit_event("direction_model", action="close")
                    if renderer is not None:
                        renderer.close()
                    return ctx.fail(f"J{index + 1} 读不到位形")
                image = render_expected(after, f"J{index + 1}")
                if image:
                    ctx.emit_event(
                        "direction_model", action="update", image=image,
                        joint=index + 1,
                        delta_deg=round(math.degrees(delta), 2),
                        text=(f"J{index + 1} 停稳（实测位姿，指令 "
                              f"{math.degrees(delta):+.1f}°）"))

                dq = [after[k] - before[k] for k in range(n)]
                cmd = float(target[index] - before[index])
                verdict = classify(index, cmd, dq,
                                   crosstalk_tol_rad=tol,
                                   min_travel_ratio=min_ratio)
                ctx.info(f"J{index + 1}：指令 {math.degrees(cmd):+.1f}°，实测 "
                         f"{verdict.real_deg:+.1f}°，编码器={verdict.text}")
                if verdict.crosstalk_joint is not None and verdict.crosstalk_deg:
                    ctx.warn(f"J{index + 1}：带动了 J"
                             f"{verdict.crosstalk_joint + 1} "
                             f"{verdict.crosstalk_deg:.2f}°"
                             f"（容差 {math.degrees(tol):g}°）")

                question = (f"J{index + 1} 已走完这一步"
                            f"（指令 {math.degrees(delta):+.1f}°）。\n"
                            "图中是 URDF 模型的实时位姿；请对照真机，目视确认"
                            "该关节的机械运动方向是否与指令一致。")
                choices = ["方向正确", "装反", "重新检测该关节", "中止检测"]
                choice = ctx.choose(question, choices, default="方向正确",
                                    image=image)
                if choice not in choices:
                    choice = "中止检测"
                if choice == "重新检测该关节":
                    retries += 1
                    ctx.warn(f"J{index + 1}：重新检测（第 {retries} 次）")
                    continue
                if choice == "中止检测":
                    ctx.warn(f"操作员中止检测（J{index + 1}）")
                    aborted = True
                    break

                if choice == "装反":
                    status = STATUS_REVERSED
                    text = STATUS_TEXT[STATUS_REVERSED]
                elif verdict.status == STATUS_NO_MOVE:
                    status = STATUS_NO_MOVE
                    text = STATUS_TEXT[STATUS_NO_MOVE]
                elif verdict.status == STATUS_CROSSTALK:
                    status = STATUS_CROSSTALK
                    text = STATUS_TEXT[STATUS_CROSSTALK]
                else:
                    status = STATUS_PASS
                    text = STATUS_TEXT[STATUS_PASS]
                if (choice == "方向正确"
                        and verdict.status == STATUS_REVERSED):
                    ctx.warn(f"J{index + 1}：编码器判为装反，但人判方向正确，"
                             "以人判为准")
                ok = status == STATUS_PASS
                ctx.log(f"判据 J{index + 1} 人判「{choice}」，"
                        f"编码器={verdict.text}，指令 "
                        f"{math.degrees(cmd):+.1f}° / 实测 "
                        f"{verdict.real_deg:+.1f}° → {'PASS' if ok else 'FAIL'}",
                        "info" if ok else "warn")
                rows.append({
                    "joint": index + 1, "ok": bool(ok),
                    "status": status, "text": text,
                    "encoder": verdict.status,
                    "manual": choice,
                    "cmd_deg": round(math.degrees(cmd), 2),
                    "real_deg": round(verdict.real_deg, 2),
                    "crosstalk_joint": (
                        None if verdict.crosstalk_joint is None
                        else verdict.crosstalk_joint + 1),
                    "crosstalk_deg": round(verdict.crosstalk_deg, 3),
                    "model_image": image,
                })
                break
            if aborted:
                break

        # 收尾回初始点，保持使能（不失能）；中止时也尽量回到已知位形。
        try:
            if home_image:
                ctx.emit_event(
                    "direction_model", action="update", image=home_image,
                    text="收尾：回到起点（实时位姿）")

            def _on_final_pose(q_cur):
                img = render_expected(q_cur, "live")
                if img:
                    ctx.emit_event(
                        "direction_model", action="update", image=img,
                        text="收尾：回起点（实时位姿）")

            if not _return_home(
                    ctx, arm, q0, speed=speed, n=n, home_eps=home_eps,
                    retry_max=home_retry_max, settle_eps=settle_eps,
                    settle_frames=settle_frames,
                    settle_timeout=settle_timeout, on_pose=_on_final_pose):
                ctx.warn("收尾未能回到起点（已超重试上限）")
            else:
                ctx.info("测试结束，已回到初始点")
        except Exception as exc:                 # noqa: BLE001
            ctx.warn(f"收尾回 q0 失败：{exc.__class__.__name__}: {exc}")

    ctx.emit_event("direction_model", action="close")
    if renderer is not None:
        renderer.close()

    failures = [f"J{r['joint']}（{r.get('text') or r['status']}）"
                for r in rows if not r["ok"]]
    data = {"rows": rows, "uid": uid_info.get("uid", "")}
    if aborted:
        detail = "操作员中止检测"
        if failures:
            detail += "：" + "、".join(failures)
        return ctx.fail(detail, data=data)
    if failures:
        return ctx.fail("未通过：" + "、".join(failures), data=data)
    return ctx.pass_(f"{n}/{n} 关节机械方向正确（人判），无串扰", data=data)


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))


# ── 本项自带：方向判据（不依赖外部模块）──────────────────────────────────
# -*- coding: utf-8 -*-
"""方向检查的纯判据：单步规划与编码器分类。

从产线脚本 ``04_方向检查.py`` 抽出的无硬件部分，便于单测：

- :func:`plan_step` —— 从基准位形只推一个关节一步；方向优先 +step，
  贴近上限时改推 −step，两边余地都不够（< ``min_step_rad``）则跳过。
- :func:`classify` —— 实测位移 → 结论：装反 > 没动 > 串扰 > 通过。

只用标准库。固件软限位是**协议常量**（与固件/URDF 同步），不是现场可调参数。
"""

import math
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

RAD2DEG = 180.0 / math.pi
DEG2RAD = math.pi / 180.0

#: 实测位移至少达到指令位移的这个比例，才算「确实动了」。
ENC_MIN_TRAVEL_RATIO = 0.5
#: 一步至少推这么多（度）才值得下结论；两边余地都不够就跳过该关节。
MIN_STEP_DEG = 1.0
MIN_STEP_RAD = MIN_STEP_DEG * DEG2RAD
#: 非目标关节的实测位移超过这个值 → 报「轴序 / 映射可疑」。
CROSSTALK_TOL_DEG = 1.0

#: 固件软限位（rad）。换固件/URDF 限位后必须同步这里。
FW_QMIN = (-2.809547, -1.727547, -2.809547, -3.071547,
           -2.809547, -1.553547, -1.553547)
FW_QMAX = (2.809547, 1.727547, 2.809547, 0.017547,
           2.809547, 1.553547, 1.553547)

STATUS_PASS = "pass"
STATUS_REVERSED = "reversed"
STATUS_NO_MOVE = "no_move"
STATUS_CROSSTALK = "crosstalk"
STATUS_TEXT = {
    STATUS_PASS: "方向正确",
    STATUS_REVERSED: "方向相反（装反）",
    STATUS_NO_MOVE: "几乎没动",
    STATUS_CROSSTALK: "自身正确，但带动了别的关节",
}


@dataclass
class JointVerdict:
    joint: int
    cmd_deg: float
    real_deg: Optional[float]
    status: str
    crosstalk_joint: Optional[int] = None
    crosstalk_deg: float = 0.0

    @property
    def label(self) -> str:
        return f"J{self.joint + 1}"

    @property
    def text(self) -> str:
        return STATUS_TEXT.get(self.status, self.status)


def plan_step(joint: int, q_base: Sequence[float], step_rad: float,
              q_min: Sequence[float], q_max: Sequence[float],
              min_step_rad: float = MIN_STEP_RAD) -> Tuple[List[float], float]:
    """从基准姿态 ``q_base`` 出发只给这一关节推一步；返回 ``(target_q, delta)``。"""
    target = [float(v) for v in q_base]
    step = abs(float(step_rad))
    room_up = float(q_max[joint] - q_base[joint])
    room_dn = float(q_base[joint] - q_min[joint])
    if room_up >= step or (room_up >= room_dn and room_up >= min_step_rad):
        delta = min(step, room_up)
    elif room_dn >= min_step_rad:
        delta = -min(step, room_dn)
    else:
        delta = 0.0
    target[joint] = float(q_base[joint] + delta)
    return target, float(delta)


def classify(joint: int, cmd_delta: float, dq: Sequence[float], *,
             crosstalk_tol_rad: float,
             min_travel_ratio: float = ENC_MIN_TRAVEL_RATIO) -> JointVerdict:
    """给一个关节的实测位移下结论：装反 > 没动 > 串扰 > 通过。"""
    crosstalk_joint = None
    crosstalk = 0.0
    for i, value in enumerate(dq):
        if i == joint:
            continue
        if abs(float(value)) > crosstalk:
            crosstalk = abs(float(value))
            crosstalk_joint = i

    real = float(dq[joint])
    need = abs(cmd_delta) * min_travel_ratio
    if abs(real) < need:
        status = STATUS_NO_MOVE
    elif cmd_delta * real < 0.0:
        status = STATUS_REVERSED
    elif crosstalk > crosstalk_tol_rad:
        status = STATUS_CROSSTALK
    else:
        status = STATUS_PASS
    return JointVerdict(
        joint=joint,
        cmd_deg=cmd_delta * RAD2DEG,
        real_deg=real * RAD2DEG,
        status=status,
        crosstalk_joint=None if status == STATUS_NO_MOVE else crosstalk_joint,
        crosstalk_deg=0.0 if status == STATUS_NO_MOVE else crosstalk * RAD2DEG,
    )
