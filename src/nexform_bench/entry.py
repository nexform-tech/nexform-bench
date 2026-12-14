# -*- coding: utf-8 -*-
"""单一入口：源码运行与 PyInstaller 冻结共用。

冻结后的 exe 没有 `python -m`，所以上位机启动子进程时用同一个 exe 加内部
标志；这些分支必须放在导入 PyQt 之前，子进程模式才不会拉起界面。
"""
from __future__ import annotations

import sys


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    if args[:1] == ["--run-child"]:
        from .runner.child import main as child_main
        return child_main(args[1:])
    if args[:1] == ["--run-listing"]:
        from .runner.listing import main as listing_main
        return listing_main(args[1:])
    if args[:1] == ["--check-rfcomm"]:
        # 构建自检：确认冻结产物里的解释器带 Bluetooth RFCOMM（DXL360S 方向项）。
        import socket
        ok = (hasattr(socket, "AF_BLUETOOTH")
              and hasattr(socket, "BTPROTO_RFCOMM"))
        print("rfcomm: ok" if ok else "rfcomm: missing")
        return 0 if ok else 1

    from .app.main import main as app_main
    return app_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
