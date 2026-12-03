# -*- coding: utf-8 -*-
"""PyInstaller 入口：包外脚本，避免相对导入。

冻结后 `sys.executable` 就是这个 exe；`nexform_bench.entry` 用内部标志
（--run-child / --run-listing / --run-pyocd）复用同一个二进制。
"""
from nexform_bench.entry import main

if __name__ == "__main__":
    raise SystemExit(main())
