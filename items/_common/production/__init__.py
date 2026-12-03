# -*- coding: utf-8 -*-
"""产线操作实现（激活、擦除激活、烧录固件、参数辨识）。

这些是**测试项侧的逻辑**，和 `items/_common/bench_hw.py` 一样属于 items；
`items/service/*.py` 是它们的入口。没有独立 CLI：操作只在界面里执行，
运行记录照常进台账与上传。
"""
