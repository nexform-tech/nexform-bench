#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LiteArm 控制板擦除激活（只擦授权扇区 6，不烧固件）。

从旧的产线上位机（litearm-production-host）「停止测试」收尾里抽出：

    连接 STM32 → 读授权记录 0x2F → 确认未使能 → DFU 权限预检
    → Arm.enter_dfu(0x15) → 等 0483:df11 → 擦除扇区 6 (0x080C0000)
    → leave(reset) → 轮询重连回读 0x2F（判据 state == 0）

判据与上位机同源：直接复用 `litearm_production_host.fullarm.erase`
（`ensure_dfu_access` / `erase_license_sector`）与 `read_license_with_retry`。

依赖：
  - 产线上位机仓库（默认 ../host_test_tool/litearm-production-host，
    可用 --host 或 LITEARM_PROD_HOST 覆盖）
  - 仓库内 sdk/litearm-python、pyusb（DFU 后端）

安全：擦除授权扇区**不可逆**；只影响许可证，不烧应用固件、不动参数区。
擦除后设备回到未激活，需要重新「激活」。

用法：
    python3 擦除激活.py
    python3 擦除激活.py --port /dev/ttyACM0 --yes
    python3 擦除激活.py --no-repair       # 不自动提权装 udev 规则
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Optional

HOST_ENV = "LITEARM_PROD_HOST"
DEFAULT_HOSTS = (
    Path(__file__).resolve().parent.parent / "host_test_tool" / "litearm-production-host",
    Path("/home/qql/sl/机械臂/host_test_tool/litearm-production-host"),
    Path("/home/qql/sl/机械臂/litearm-production-host"),
)

CDC_VID = 0x1D50
CDC_PID = 0x606F


# ---------------------------------------------------------------- 输出
# 与产线上位机测试项脚本同一套：banner → step → 步骤汇总 → 测试结果。

_LEVELS = {"INFO": "[INFO]", "OK": "[ OK ]", "WARN": "[WARN]", "ERROR": "[ERR ]"}
_ALIAS = {"info": "INFO", "ok": "OK", "warn": "WARN", "warning": "WARN",
          "error": "ERROR", "err": "ERROR", "fatal": "ERROR"}
_COLOR = {"INFO": "\033[36m", "OK": "\033[32m", "WARN": "\033[33m", "ERROR": "\033[31m"}
_RESET = "\033[0m"


def _color_on():
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def log(text, level="INFO"):
    key = str(level or "INFO").strip()
    level = key.upper() if key.upper() in _LEVELS else _ALIAS.get(key.lower(), "INFO")
    tag = _LEVELS[level]
    if _color_on():
        text = f"{_COLOR[level]}{text}{_RESET}"
        tag = f"{_COLOR[level]}{tag}{_RESET}"
    print(f"{tag} {text}", flush=True)


def banner(item, conditions=None):
    print("=" * 78, flush=True)
    print(f"测试项目：{item}", flush=True)
    if conditions:
        if isinstance(conditions, dict):
            for k, v in conditions.items():
                print(f"测试条件：{k}={v}", flush=True)
        else:
            for line in (conditions if isinstance(conditions, (list, tuple))
                         else [conditions]):
                print(f"测试条件：{line}", flush=True)
    print("-" * 78, flush=True)


STEPS = []


def step(name, ok, detail=""):
    ok = bool(ok)
    line = (f"{len(STEPS) + 1}. {name}："
            f"{'通过' if ok else '未通过'}")
    if detail:
        line += f" — {detail}"
    STEPS.append((str(name), ok, str(detail)))
    log(line, "OK" if ok else "ERROR")
    return ok


def _steps_summary():
    if not STEPS:
        return
    print("-" * 78, flush=True)
    print("步骤汇总：", flush=True)
    for i, (name, ok, detail) in enumerate(STEPS, 1):
        print(f"  {i:>2}. [{'OK' if ok else 'FAIL'}] {name}"
              + (f" — {detail}" if detail else ""), flush=True)
    n_ok = sum(1 for _n, ok, _d in STEPS if ok)
    print(f"  合计：{len(STEPS)} 步，通过 {n_ok}，未通过 {len(STEPS) - n_ok}",
          flush=True)


def result(ok, detail="", extra=None):
    _steps_summary()
    print("-" * 78, flush=True)
    log(f"测试结果：{'通过' if ok else '未通过'}", "OK" if ok else "ERROR")
    if detail:
        print(f"明细：{detail}", flush=True)
    if extra:
        if isinstance(extra, dict):
            for k, v in extra.items():
                print(f"  {k}: {v}", flush=True)
        else:
            for line in extra:
                print(f"  {line}", flush=True)
    print("=" * 78, flush=True)
    return 0 if ok else 1


def error(detail):
    _steps_summary()
    log(str(detail), "ERROR")
    return 2


class Aborted(Exception):
    pass


def ask(prompt, default=""):
    suffix = f"（默认 {default}）" if default != "" else ""
    try:
        text = input(f"? {prompt}{suffix}: ").strip()
    except (EOFError, KeyboardInterrupt):
        raise Aborted("操作者中止") from None
    if text.lower() in ("q", "quit", "exit"):
        raise Aborted("操作者中止")
    return text or str(default)


def ask_yes_no(prompt, default=False):
    d = "Y/n" if default else "y/N"
    return ask(f"{prompt} [{d}]", "y" if default else "n").lower() in (
        "y", "yes", "是", "1", "true", "ok", "好")


# ---------------------------------------------------------------- 仓库与 SDK

def find_host(explicit: str) -> Path:
    candidates = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env = os.environ.get(HOST_ENV, "").strip()
    if env:
        candidates.append(Path(env).expanduser())
    candidates.extend(DEFAULT_HOSTS)
    for root in candidates:
        try:
            root = root.resolve()
        except OSError:
            continue
        if (root / "litearm_hw" / "hw" / "activation.py").is_file():
            return root
    raise SystemExit(
        "找不到产线上位机仓库（含 litearm_hw/hw/activation.py）。\n"
        "请用 --host 指定仓库根，或设 LITEARM_PROD_HOST。"
    )


def load_modules(host: Path):
    sys.path.insert(0, str(host))
    sdk_src = host / "sdk" / "litearm-python" / "src"
    if sdk_src.is_dir():
        sys.path.insert(0, str(sdk_src))
    import litearm  # type: ignore
    from litearm_production_host.fullarm import erase, link  # type: ignore
    return litearm, erase, link


def list_cdc_ports() -> list[str]:
    try:
        from serial.tools import list_ports  # type: ignore
    except ImportError:
        import glob
        return sorted(glob.glob("/dev/ttyACM*"))
    ports = []
    for info in list_ports.comports():
        if info.vid == CDC_VID and info.pid == CDC_PID:
            ports.append(str(info.device))
    return sorted(ports)


# ---------------------------------------------------------------- 主流程

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="LiteArm 控制板擦除激活（DFU 擦除授权扇区 6）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  python3 擦除激活.py\n"
            "  python3 擦除激活.py --port /dev/ttyACM0 --yes\n"
            "  python3 擦除激活.py --no-repair\n"
        ),
    )
    parser.add_argument("--port", default="", help="STM32 串口；留空自动找 1d50:606f")
    parser.add_argument("--host", default="", help="产线上位机仓库根")
    parser.add_argument("--timeout", type=float, default=60.0,
                        help="等 DFU 枚举与擦除后重连的秒数（默认 60）")
    parser.add_argument("--no-repair", action="store_true",
                        help="缺 udev 权限时不尝试自动提权安装规则")
    parser.add_argument("--disable", action="store_true",
                        help="机械臂已使能时先失能（有负载会下垂，必须先支撑）")
    parser.add_argument("--force", action="store_true", help="未激活也执行擦除")
    parser.add_argument("--yes", "-y", action="store_true", help="跳过确认")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    banner("擦除激活（DFU 擦除授权扇区 6）", {
        "端口": args.port or "自动探测",
        "强制": "是" if args.force else "否",
    })
    try:
        return _run(args)
    except Aborted as exc:
        return result(False, f"已中止：{exc}")
    except SystemExit as exc:
        return error(str(exc))
    except KeyboardInterrupt:
        return result(False, "操作者中断。")
    except Exception as exc:  # noqa: BLE001
        return error(f"{exc.__class__.__name__}: {exc}")


def _run(args: argparse.Namespace) -> int:
    host = find_host(args.host)
    litearm, erase, link = load_modules(host)
    step("仓库", True, str(host))

    # 1. 串口
    before = set(list_cdc_ports())
    if args.port:
        port = args.port
    elif not before:
        detail = "未找到 LiteArm CDC (1d50:606f)；请插好 USB 或用 --port 指定"
        step("串口", False, detail)
        return result(False, detail)
    elif len(before) > 1:
        detail = (f"发现多个 LiteArm CDC：{', '.join(sorted(before))}；"
                  "请用 --port 明确指定（板载 gs_usb CAN 桥也报 1d50:606f）")
        step("串口", False, detail)
        return result(False, detail)
    else:
        port = next(iter(before))
    step("串口", True, port)

    try:
        arm = litearm.Arm(port).connect()
    except Exception as exc:  # noqa: BLE001
        step("连接", False, f"{port}：{exc}")
        return result(False, f"连接 {port} 失败")
    step("连接", True, f"{port}，固件 {getattr(arm, 'firmware', '?')}")

    try:
        # 2. 读授权
        try:
            info = arm.license(timeout=2.0)
        except Exception as exc:  # noqa: BLE001
            step("读授权", False, str(exc))
            return result(False, "读取授权记录（0x2F）失败")
        uid = info.uid_hex
        step("读授权", True, f"UID {uid}，{info.state_name}（state={info.state}）")

        if not info.activated and not args.force:
            log("设备当前未激活，无需擦除；确需强制执行请加 --force。")
            return result(True, "设备当前未激活，无需擦除")
        if info.activated:
            log(f"当前激活记录：cust_id={info.cust_id}，issued={info.issued}，"
                f"flags={info.flags}")

        # 3. 使能预检（enter_dfu 要求未使能）
        state = None
        try:
            state = arm.get_state(refresh=True, timeout=1.0).value
        except Exception as exc:  # noqa: BLE001
            log(f"读取状态帧失败：{exc}（继续，进 DFU 由固件门禁兜底）", "WARN")
        if state and state.enabled:
            if not args.disable:
                detail = ("机械臂处于使能状态，拒绝进 DFU。"
                          "请先支撑住机械臂并手动失能，或加 --disable（有负载会下垂）。")
                step("使能预检", False, detail)
                return result(False, detail)
            log("机械臂已使能，按 --disable 执行失能；请确认已支撑。", "WARN")
            if not args.yes and not ask_yes_no("确认已支撑、可以失能？", default=False):
                return result(False, "操作者取消。")
            try:
                arm.disable()
                state = arm.get_state(refresh=True, timeout=1.0).value
            except Exception as exc:  # noqa: BLE001
                step("失能", False, str(exc))
                return result(False, "失能失败")
            if state and state.enabled:
                step("使能预检", False, "disable 后仍报告 enabled，拒绝进 DFU")
                return result(False, "disable 后仍报告 enabled")
            step("失能", True, "已失能")
        else:
            step("使能预检", True, "未使能，可进 DFU")

        # 4. DFU 权限预检 —— 失败绝不进入 DFU（否则板子卡在 bootloader）
        blocker = erase.preflight_dfu_access()
        if blocker:
            if args.no_repair:
                step("DFU 权限", False, blocker)
                return result(False, f"DFU 权限不足：{blocker}")
            log("DFU 权限不足，尝试自动提权安装 udev 规则…")
            blocker = erase.ensure_dfu_access()
            if blocker:
                step("DFU 权限", False, blocker)
                return result(False, f"DFU 权限不足：{blocker}")
        step("DFU 权限", True, "可打开 0483:df11")

        # 5. 确认
        log("-" * 66)
        log(f"UID      : {uid}")
        log(f"当前状态 : {info.state_name}（state={info.state}）")
        log("目标     : 擦除授权扇区 6（0x080C0000）")
        log("影响     : 只擦许可证记录，不烧应用固件、不动参数区；")
        log("           擦除后设备回到未激活，需要重新「激活」恢复授权。")
        log("-" * 66)
        if not args.yes and not ask_yes_no("确认擦除激活？", default=False):
            return result(False, "操作者取消。")

        # 6. 进 DFU
        try:
            log("发送 enter_dfu (0x15)…")
            arm.enter_dfu()
        except KeyboardInterrupt:
            step("enter_dfu", False, "用户中断；设备可能停在 DFU，需重新烧录或重新上电")
            return result(False, "用户中断（设备可能停在 DFU）")
        except Exception as exc:  # noqa: BLE001
            step("enter_dfu", False, str(exc))
            return result(False, "进入 DFU 失败")
        finally:
            try:
                arm.close()
            except Exception:  # noqa: BLE001
                pass
        step("enter_dfu", True, "设备已交棒 ROM bootloader")

        # 7. 擦除扇区 6（内部会等 DFU、擦除、leave reset）
        try:
            message = erase.erase_license_sector(
                progress=lambda msg: log(msg),
                appear_timeout_s=args.timeout,
            )
        except KeyboardInterrupt:
            step("擦除", False, "用户中断；设备可能处于 DFU，请重新执行或断电重上电")
            return result(False, "用户中断（设备可能处于 DFU）")
        except Exception as exc:  # noqa: BLE001
            step("擦除", False, str(exc))
            return result(False, "擦除授权扇区失败")
        step("擦除", True, message)

        # 8. 重连回读 0x2F（判据 state == 0，且 UID 必须是同一块板）
        log("等待设备重枚举并回读授权记录…")

        def make_link(note):
            lk = link.Stm32Link("", note)
            lk.connect()          # read_license() 要求已连接
            return lk

        after, last_exc = link.read_license_with_retry(
            make_link,
            timeout_s=args.timeout,
            log=lambda msg: log(msg),
        )
        if after is None:
            step("回读", False, f"重连读取失败：{last_exc}")
            return result(False, "擦除后重连回读失败")
        if after.uid_hex != uid:
            step(
                "回读", False,
                f"重连到另一块板（回读 UID {after.uid_hex}，原 UID {uid}）；"
                "无法确认原板状态，请手工确认。",
            )
            return result(False, "重连到另一块板，无法确认原板状态")
        if after.state != 0:
            step("回读", False, f"擦除后仍为 {after.state_name}（state={after.state}）")
            return result(False, "擦除后回读仍为已激活")
        step("回读", True, f"UID {after.uid_hex}，{after.state_name}（state=0）")
        return result(True, f"擦除激活成功：UID {after.uid_hex}，state=0")
    finally:
        try:
            arm.close()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    sys.exit(main())
