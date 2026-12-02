# -*- coding: utf-8 -*-
"""产线工具命令行。

    python -m nexform_bench.production activate [--yes] ...
    python -m nexform_bench.production erase-license [--yes] ...
    python -m nexform_bench.production flash --bin fw.hex [--yes]
    python -m nexform_bench.production identify [--yes]

``--yes`` 会跳过所有人工确认，仅供自动化/无人值守；危险动作仍会在日志里
留下「自动确认」。
"""
from __future__ import annotations

import argparse
import json

from . import activate, erase_license, flash, identify
from .config import ProductionConfig, load_production_config
from .report import Context


def _config_or_default() -> ProductionConfig:
    """烧录/辨识不强制要配置：文件不存在就用默认值，文件坏了就明确报错。"""
    from .config import default_config_path

    if not default_config_path().is_file():
        return ProductionConfig()
    return load_production_config()


def _finish(ctx: Context, result: dict, as_json: bool) -> int:
    ok = bool(result.get("ok"))
    summary = ctx.summary()
    payload = {
        "ok": ok,
        "detail": result.get("detail", ""),
        "data": result.get("data", {}),
        **summary,
    }
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print("-" * 66)
        print(f"结果：{'通过' if ok else '未通过'} — {payload['detail']}")
        print(f"步骤：{summary['passed']} 通过，{summary['failed']} 未通过")
        print("=" * 66)
    return 0 if ok else 1


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--yes", "-y", action="store_true", help="跳过所有人工确认")
    parser.add_argument("--json", action="store_true", help="只输出 JSON 结果")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="NexForm Bench 产线服务操作（激活 / 擦除 / 烧录 / 辨识）")
    sub = parser.add_subparsers(dest="action", required=True)

    p = sub.add_parser("activate", help="写激活记录（0x3F）")
    _add_common(p)
    p.add_argument("--port", default="", help="STM32 CDC 串口（默认自动探测）")
    p.add_argument("--license", default="", help="本地凭据 JSON（不联网）")
    p.add_argument("--config", default="", help="production.yaml 路径")
    p.add_argument("--url", default="", help="覆盖激活服务地址")
    p.add_argument("--disable", action="store_true",
                   help="已使能时先失能（有负载会下垂，必须先支撑）")
    p.add_argument("--force", action="store_true", help="已激活也重新写入")

    p = sub.add_parser("erase-license", help="DFU 擦除授权扇区 6")
    _add_common(p)
    p.add_argument("--port", default="", help="STM32 CDC 串口（默认自动探测）")
    p.add_argument("--timeout", type=float, default=60.0,
                   help="等 DFU 枚举与擦除后重连的秒数（默认 60）")
    p.add_argument("--disable", action="store_true",
                   help="已使能时先失能（有负载会下垂，必须先支撑）")
    p.add_argument("--force", action="store_true", help="未激活也执行擦除")
    p.add_argument("--no-repair", action="store_true",
                   help="缺 udev 权限时不尝试自动提权安装规则")

    p = sub.add_parser("flash", help="pyocd / DAPLink SWD 烧录固件")
    _add_common(p)
    p.add_argument("--bin", required=True, help="固件文件：.bin/.hex/.elf")
    p.add_argument("--target", default="", help="pyocd target（默认 stm32h723xx）")
    p.add_argument("--probe", default="", help="pyocd 探针 unique ID（-u）")
    p.add_argument("--frequency", default="", help="SWD 时钟（默认 400k）")
    p.add_argument("--connect", default="",
                   choices=("", "attach", "halt", "pre-reset", "under-reset"),
                   help="pyocd 连接模式（默认 attach）")
    p.add_argument("--addr", default="", help=".bin 写入地址（默认 0x08000000）")
    p.add_argument("--pyocd", default="", help="pyocd 路径（默认从 PATH 找）")
    p.add_argument("--port", default="", help="使能预检用的串口")
    p.add_argument("--sdk-src", default="", help="litearm-python 源码目录")
    p.add_argument("--disable", action="store_true",
                   help="已使能时先失能（有负载会下垂，必须先支撑）")
    p.add_argument("--timeout", type=float, default=20.0,
                   help="烧录后等 CDC 重枚举的秒数（默认 20）")

    p = sub.add_parser("identify", help="机械臂参数辨识（10_identify）")
    _add_common(p)
    p.add_argument("--port", default="", help="串口设备；留空则自动/交互选择")
    p.add_argument("--cycles", type=int, default=3,
                   help="每段激励轮次（最少 3，默认 3）")
    p.add_argument("--output", default="",
                   help="YAML 输出文件或目录；默认 ./ident_result/SN_<时间戳>.yaml")
    p.add_argument("--sn-template", default="", help="SN 模板 YAML")
    p.add_argument("--coeffs", default="", help="傅里叶激励系数文件")
    p.add_argument("--home-first", action="store_true",
                   help="开始前回零（折叠/顶限位时用，最长约 60 s）")
    p.add_argument("--bin-dir", default="", help="10_identify 与 litearm-cpp 所在目录")
    p.add_argument("--repo", default="", help="litearm-ident-gui 仓库根")
    p.add_argument("--keep-temp", action="store_true", help="保留临时输出目录")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    ctx = Context(yes=bool(args.yes))

    try:
        if args.action == "activate":
            result = activate.run(
                ctx, port=args.port, license_path=args.license,
                config_path=args.config, url=args.url,
                disable=args.disable, force=args.force)
        elif args.action == "erase-license":
            result = erase_license.run(
                ctx, port=args.port, timeout=args.timeout,
                disable=args.disable, force=args.force,
                repair=not args.no_repair)
        elif args.action == "flash":
            config = _config_or_default()
            flash_cfg = config.flash
            result = flash.run(
                ctx, firmware=args.bin,
                target=args.target or str(flash_cfg.get("target") or
                                          flash.DEFAULT_TARGET),
                probe=args.probe,
                frequency=args.frequency or str(flash_cfg.get("frequency") or
                                                flash.DEFAULT_FREQUENCY),
                connect=args.connect or str(flash_cfg.get("connect") or
                                            flash.DEFAULT_CONNECT),
                addr=args.addr or str(flash_cfg.get("addr") or
                                      hex(flash.DEFAULT_FLASH_ADDR)),
                pyocd_path=args.pyocd or str(flash_cfg.get("pyocd") or ""),
                port=args.port, disable=args.disable,
                wait_s=args.timeout, sdk_src=args.sdk_src)
        elif args.action == "identify":
            config = _config_or_default()
            ident_cfg = config.identify
            result = identify.run(
                ctx, port=args.port, cycles=args.cycles, output=args.output,
                sn_template=args.sn_template, coeffs=args.coeffs,
                home_first=args.home_first,
                bin_dir=args.bin_dir or str(ident_cfg.get("bin_dir") or ""),
                repo=args.repo or str(ident_cfg.get("repo") or ""),
                keep_temp=args.keep_temp)
        else:                                    # pragma: no cover
            return 2
    except KeyboardInterrupt:
        ctx.warn("操作者中断")
        return 2
    except Exception as exc:                     # noqa: BLE001
        ctx.error(f"{exc.__class__.__name__}: {exc}")
        return 2
    return _finish(ctx, result, bool(args.json))


if __name__ == "__main__":                       # pragma: no cover
    raise SystemExit(main())
