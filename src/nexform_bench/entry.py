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
    if args[:1] == ["--run-pyocd"]:
        # 冻结包里调用内置 pyocd，而不是依赖系统 PATH 上的同名可执行文件。
        from pyocd.__main__ import main as pyocd_main
        sys.argv = [sys.argv[0], *args[1:]]
        return int(pyocd_main() or 0)
    if args[:1] == ["--run-identify"]:
        # 调试/自检：直接执行包内的 10_identify。
        import os

        from .paths import data_root

        items_dir = data_root() / "items"
        if str(items_dir) not in sys.path:
            sys.path.insert(0, str(items_dir))
        from _common.production.identify import discover_tools
        tool = discover_tools().identify
        if tool is None:
            print("未找到 10_identify", file=sys.stderr)
            return 2
        os.execv(str(tool), [str(tool), *args[1:]])
        return 0

    from .app.main import main as app_main
    return app_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
