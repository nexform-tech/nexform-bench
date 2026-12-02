# -*- coding: utf-8 -*-
"""把产线工具的步骤记录接到测试项 `ctx` 上。

`nexform_bench.production` 的操作函数只要求一个 `report` 对象，提供
`info/ok/warn/error/step/confirm`。测试项里用这个适配器，日志进入运行台账，
人工确认走界面，而不是命令行。
"""
from __future__ import annotations


class ItemReport:
    def __init__(self, ctx):
        self.ctx = ctx

    def info(self, text: str) -> None:
        self.ctx.info(str(text))

    def ok(self, text: str) -> None:
        self.ctx.ok(str(text))

    def warn(self, text: str) -> None:
        self.ctx.warn(str(text))

    def error(self, text: str) -> None:
        self.ctx.error(str(text))

    def step(self, name: str, ok: bool, detail: str = "") -> bool:
        ok = bool(ok)
        text = f"{name}：{'通过' if ok else '未通过'}"
        if detail:
            text += f" — {detail}"
        self.ctx.log(text, "ok" if ok else "error")
        return ok

    def confirm(self, prompt: str, default: bool = False) -> bool:
        return self.ctx.confirm(str(prompt), default=bool(default))
