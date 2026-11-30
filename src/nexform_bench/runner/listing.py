# -*- coding: utf-8 -*-
"""在独立进程里列出测试项清单（上位机不导入测试项代码）。

    python -m nexform_bench.runner.listing --items-dir items [--json]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .discover import discover


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="列出 NexForm Bench 测试项")
    ap.add_argument("--items-dir", action="append", default=[])
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    discovery = discover([Path(p) for p in (args.items_dir or [])])
    payload = discovery.as_dict()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
        return 0

    for spec in discovery.ordered():
        print(f"{spec.order:>4}  {spec.id:<28} {spec.title}  [{spec.domain}]")
    for err in discovery.errors:
        print(f"ERROR  {err.get('path')}: {err.get('error')}", flush=True)
    for shadow in discovery.shadows:
        print(f"SHADOW {shadow['id']}: {shadow['overridden_from']} → "
              f"{shadow['overridden_by']}")
    return 0 if not discovery.errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
