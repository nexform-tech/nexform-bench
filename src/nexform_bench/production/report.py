# -*- coding: utf-8 -*-
"""产线工具的步骤记录与人工确认。

每条 ``step`` 同时打印并记录，结束时输出汇总。危险动作（写激活、擦除扇区、
写 Flash 零点、烧录固件）必须走 :meth:`Context.confirm`；``--yes`` 只在
自动化场景使用，``--yes`` 也会在日志里留下「自动确认」。
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Dict, List, Tuple


@dataclass
class Context:
    yes: bool = False
    steps: List[Tuple[str, bool, str]] = field(default_factory=list)

    # ── 输岀 ────────────────────────────────────────────────────────────────
    def info(self, text: str) -> None:
        print(f"[INFO] {text}", flush=True)

    def ok(self, text: str) -> None:
        print(f"[ OK ] {text}", flush=True)

    def warn(self, text: str) -> None:
        print(f"[WARN] {text}", file=sys.stderr, flush=True)

    def error(self, text: str) -> None:
        print(f"[ERR ] {text}", file=sys.stderr, flush=True)

    def step(self, name: str, ok: bool, detail: str = "") -> bool:
        ok = bool(ok)
        self.steps.append((str(name), ok, str(detail)))
        line = f"{len(self.steps)}. {name}：{'通过' if ok else '未通过'}"
        if detail:
            line += f" — {detail}"
        self.ok(line) if ok else self.error(line)
        return ok

    def summary(self) -> Dict[str, object]:
        passed = sum(1 for _n, ok, _d in self.steps if ok)
        return {
            "steps": [
                {"name": name, "ok": ok, "detail": detail}
                for name, ok, detail in self.steps
            ],
            "passed": passed,
            "failed": len(self.steps) - passed,
        }

    # ── 人工确认 ────────────────────────────────────────────────────────────
    def confirm(self, prompt: str, default: bool = False) -> bool:
        if self.yes:
            # --yes 的语义是「跳过确认并继续」，不是「取默认值」。
            self.warn(f"自动确认：{prompt} → 继续")
            return True
        if not sys.stdin.isatty():
            raise RuntimeError(f"非交互终端，无法确认：{prompt}（自动化请加 --yes）")
        suffix = "[Y/n]" if default else "[y/N]"
        raw = input(f"? {prompt} {suffix}：").strip().lower()
        if not raw:
            return bool(default)
        return raw in ("y", "yes", "1", "是", "好")
