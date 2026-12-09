#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LiteArm 控制板激活（CMD_ACTIVATE 0x3F）。

从旧的产线上位机（litearm-production-host）里抽出「开始测试时领凭据并写激活」
这一段，做成可单独运行的 CLI：

    连接 STM32 → 读授权记录 0x2F（UID/激活状态）→ 未激活则领凭据
    → 确认未使能 → Arm.activate(0x3F) → 回读 0x2F 验证

凭据来源二选一：
  - 云端（默认）：按 UID 向 production.yaml 里的激活服务领一份厂商预置凭据；
    请求会提交 production.yaml 里的联系人信息（姓名/电话/邮箱等）。
  - 本地文件：--license lic.json，不联网。

判据与上位机同源：直接复用 `litearm_hw.hw.activation`（请求/凭据解析）和
`litearm_python` 的 `Arm.license/activate`，不另写一套。

依赖：
  - 产线上位机仓库（默认 ../host_test_tool/litearm-production-host，
    可用 --host 或 LITEARM_PROD_HOST 覆盖）
  - 仓库内 sdk/litearm-python

安全：写激活是写板子 Flash，可用「擦除激活」撤销；写入前必须未使能。

用法：
    python3 激活.py
    python3 激活.py --port /dev/ttyACM0 --yes
    python3 激活.py --license lic.json
"""

from __future__ import annotations

import argparse
import os
import sys
import time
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
    from litearm_hw.hw import activation as act  # type: ignore
    from litearm_hw.hw.production_config import load_production_config  # type: ignore
    return litearm, act, load_production_config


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
        description="LiteArm 控制板激活（0x3F）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  python3 激活.py\n"
            "  python3 激活.py --port /dev/ttyACM0 --yes\n"
            "  python3 激活.py --license lic.json\n"
        ),
    )
    parser.add_argument("--port", default="", help="STM32 串口；留空自动找 1d50:606f")
    parser.add_argument("--host", default="", help="产线上位机仓库根")
    parser.add_argument("--config", default="", help="production.yaml 路径（默认仓库根下）")
    parser.add_argument("--license", default="", help="本地凭据 JSON（不联网）")
    parser.add_argument("--url", default="", help="覆盖激活服务地址（默认取 production.yaml）")
    parser.add_argument("--disable", action="store_true",
                        help="机械臂已使能时先失能（有负载会下垂，必须先支撑）")
    parser.add_argument("--force", action="store_true", help="已激活也重新写入")
    parser.add_argument("--yes", "-y", action="store_true", help="跳过确认")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    banner("激活（0x3F 写授权记录）", {
        "端口": args.port or "自动探测",
        "凭据来源": "本地文件" if args.license else "云端 / 配置",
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
    litearm, act, load_production_config = load_modules(host)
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

        if info.activated and not args.force:
            log(f"设备已激活：cust_id={info.cust_id}，issued={info.issued}，"
                f"flags={info.flags}")
            log("无需重复写入；确需重写请加 --force。")
            return result(True, "设备已激活，无需重复写入")

        # 3. 凭据来源
        license_path = Path(args.license).expanduser() if args.license else None
        if license_path is not None:
            if not license_path.is_file():
                step("读取凭据", False, f"文件不存在：{license_path}")
                return result(False, f"凭据文件不存在：{license_path}")
            try:
                lic = act.parse_license(
                    license_path.read_text(encoding="utf-8"), expected_uid=uid
                )
            except (act.LicenseFileError, OSError) as exc:
                step("读取凭据", False, str(exc))
                return result(False, "本地凭据解析失败")
            step("读取凭据", True, f"本地文件 {license_path}")
            source_desc = f"本地凭据 {license_path}"
        else:
            config_path = Path(args.config).expanduser() if args.config else host / "production.yaml"
            if not config_path.is_file():
                step("配置", False, f"未找到 production.yaml：{config_path}")
                return result(False, "未找到 production.yaml")
            try:
                pc = load_production_config(str(config_path))
            except Exception as exc:  # noqa: BLE001
                step("配置", False, str(exc))
                return result(False, "production.yaml 解析失败")
            url = args.url or pc.activation_url
            payload = {
                "uid": uid,
                "contact": pc.contact,
                "consent": {"granted": True, "text_version": pc.consent_text_version},
                "diagnostics": pc.diagnostics,
            }
            log("-" * 66)
            log(f"激活服务 : {url}")
            log("将提交 production.yaml 中的联系人信息（姓名/电话/邮箱等）领取凭据。")
            log("-" * 66)
            if not args.yes and not ask_yes_no("向激活服务提交以上信息？", default=False):
                return result(False, "操作者取消。")
            try:
                request = act.build_request(payload)
                lic = act.request_license(url, request, expected_uid=uid)
            except (act.ActivationError, act.LicenseFileError) as exc:
                reason = getattr(exc, "reason", "")
                detail = f"{reason + '：' if reason else ''}{exc}"
                step("领取凭据", False, detail)
                return result(False, f"领取凭据失败：{detail}")
            step("领取凭据", True, f"cust_id={lic['cust_id']}，issued={lic['issued']}")
            source_desc = f"云端 {url}"

        # 4. 使能预检
        state = None
        try:
            state = arm.get_state(refresh=True, timeout=1.0).value
        except Exception as exc:  # noqa: BLE001
            log(f"读取状态帧失败：{exc}（继续，写激活由固件门禁兜底）", "WARN")
        if state and state.enabled:
            if not args.disable:
                detail = ("机械臂处于使能状态，拒绝写激活。"
                          "请先支撑住机械臂并手动失能，或加 --disable（有负载会下垂）。")
                step("使能预检", False, detail)
                return result(False, detail)
            log("机械臂已使能，按 --disable 执行失能；请确认已支撑。", "WARN")
            if not args.yes and not ask_yes_no("确认已支撑、可以失能？", default=False):
                return result(False, "操作者取消。")
            try:
                arm.disable()
                time.sleep(0.3)
                state = arm.get_state(refresh=True, timeout=1.0).value
            except Exception as exc:  # noqa: BLE001
                step("失能", False, str(exc))
                return result(False, "失能失败")
            if state and state.enabled:
                step("使能预检", False, "disable 后仍报告 enabled，拒绝写激活")
                return result(False, "disable 后仍报告 enabled")
            step("失能", True, "已失能")
        else:
            step("使能预检", True, "未使能，可写激活")

        # 5. 确认
        log("-" * 66)
        log(f"UID      : {uid}")
        log(f"凭据来源 : {source_desc}")
        log(f"cust_id  : {lic['cust_id']}，issued={lic['issued']}，flags={lic['flags']}")
        log("影响     : 写板子授权记录（Flash），可用「擦除激活」撤销。")
        log("-" * 66)
        if not args.yes and not ask_yes_no("确认写入激活？", default=False):
            return result(False, "操作者取消。")

        # 6. 写入并回读
        try:
            arm.activate(
                cust_id=int(lic["cust_id"]),
                issued=int(lic["issued"]),
                flags=int(lic.get("flags") or 0),
                mac=lic["mac"],
            )
        except Exception as exc:  # noqa: BLE001
            step("写激活", False, str(exc))
            return result(False, "写入激活（0x3F）失败")
        step("写激活", True, f"cust_id={lic['cust_id']}，issued={lic['issued']}")
        try:
            after = arm.license(timeout=2.0)
        except Exception as exc:  # noqa: BLE001
            step("回读", False, f"写入后回读失败：{exc}")
            return result(False, "写入后回读失败")
        if not after.activated:
            step("回读", False, f"写入后仍为 {after.state_name}（state={after.state}）")
            return result(False, "写入后回读仍未激活")
        step("回读", True, f"{after.state_name}（state={after.state}，"
                           f"cust_id={after.cust_id}）")
        return result(True, f"激活成功：cust_id={after.cust_id}，state={after.state}")
    finally:
        try:
            arm.close()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    sys.exit(main())
