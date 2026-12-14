#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LiteArm 控制板擦除激活（只擦授权扇区 6，不烧固件）—— 手动 CLI。

真正的实现在随包的 `nexform_bench.erase` 里；运行收尾钩子默认**进程内**调用
同一份代码，不再需要 `litearm-production-host` checkout 或系统 Python 依赖。

流程：连接 STM32 → 读 0x2F → 确认未使能 → DFU 权限预检 → 0x15 进 DFU
      → 等 0483:df11 → 擦扇区 6 (0x080C0000) → leave(reset) → 重连回读 state==0

安全：擦除授权扇区**不可逆**；只影响许可证，不烧应用固件、不动参数区。

用法：
    python3 tools/activation/erase_license.py
    python3 tools/activation/erase_license.py --port /dev/ttyACM0 --yes
    python3 tools/activation/erase_license.py --disable   # 允许先失能（会下垂）
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="LiteArm 擦除激活（扇区 6）")
    parser.add_argument("--port", default="", help="STM32 串口；留空自动找 1d50:606f")
    parser.add_argument("--timeout", type=float, default=60.0,
                        help="等 DFU 出现/重枚举的时间（秒）")
    parser.add_argument("--disable", action="store_true",
                        help="机械臂已使能时先失能（有负载会下垂，必须先支撑）")
    parser.add_argument("--yes", "-y", action="store_true", help="跳过确认")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    if not args.yes:
        try:
            answer = input("将进入 DFU 擦除授权扇区 6（不可逆）。"
                           "确认继续？[y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("已取消。")
            return 1
        if answer not in ("y", "yes", "是"):
            print("已取消。")
            return 1

    from nexform_bench.erase import run_erase

    def log(level: str, text: str) -> None:
        print(f"[{str(level).upper():5s}] {text}", flush=True)

    result = run_erase(port=args.port, dfu_timeout_s=args.timeout,
                       disable_if_enabled=bool(args.disable), log=log)
    if result.get("ok"):
        print(f"擦除成功：UID {result.get('uid')}，state={result.get('state')}")
        return 0
    print(f"擦除失败：{result.get('detail')}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
