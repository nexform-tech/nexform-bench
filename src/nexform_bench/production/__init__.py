# -*- coding: utf-8 -*-
"""产线服务操作：激活、擦除激活、烧录固件、参数辨识。

这些操作**不是测试项**：它们不进入正常测试顺序，也不产生上传记录。
与 :mod:`nexform_bench.maintenance` 一样，每次只连一次设备、执行、断开。

命令行::

    python -m nexform_bench.production activate
    python -m nexform_bench.production erase-license
    python -m nexform_bench.production flash --bin firmware.hex
    python -m nexform_bench.production identify
"""
from .cli import main

__all__ = ["main"]
