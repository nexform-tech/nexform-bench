#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LiteArm 控制板激活（CMD_ACTIVATE 0x3F）—— 手动 CLI。

真正的实现在随包的 `nexform_bench.activation` 里；运行前置钩子默认**进程内**
调用同一份代码，不再需要 `litearm-production-host` checkout 或系统里的额外依赖。

凭据来源二选一：
  - 云端（默认）：`config/production.yaml`（从 `.example` 复制并填写联系人）；
  - 本地文件：`--license lic.json`，不联网。

用法：
    python3 tools/activation/activate.py
    python3 tools/activation/activate.py --port /dev/ttyACM0 --yes
    python3 tools/activation/activate.py --license lic.json
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="LiteArm 控制板激活（0x3F）")
    parser.add_argument("--port", default="", help="STM32 串口；留空自动找 1d50:606f")
    parser.add_argument("--config", default="",
                        help="production.yaml 路径（默认 config/production.yaml）")
    parser.add_argument("--license", default="", help="本地凭据 JSON（不联网）")
    parser.add_argument("--disable", action="store_true",
                        help="机械臂已使能时先失能（有负载会下垂，必须先支撑）")
    parser.add_argument("--force", action="store_true", help="已激活也重新写入")
    parser.add_argument("--yes", "-y", action="store_true", help="跳过确认")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    if not args.yes:
        try:
            answer = input("将写入板子授权记录（Flash），可用「擦除激活」撤销。"
                           "确认继续？[y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("已取消。")
            return 1
        if answer not in ("y", "yes", "是"):
            print("已取消。")
            return 1

    from nexform_bench.activation import run_activation

    def log(level: str, text: str) -> None:
        print(f"[{str(level).upper():5s}] {text}", flush=True)

    result = run_activation(
        port=args.port,
        license_file=Path(args.license).expanduser() if args.license else None,
        config_path=Path(args.config).expanduser() if args.config else None,
        force=bool(args.force),
        disable_if_enabled=bool(args.disable),
        log=log)
    if result.get("ok"):
        print(f"激活成功：cust_id={result.get('cust_id')}，state={result.get('state')}")
        return 0
    print(f"激活失败：{result.get('detail')}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
