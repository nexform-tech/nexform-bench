#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fetch the latest litearm / litegrip SDK sources from GitHub.

The binary build calls :func:`fetch_latest` before PyInstaller; the source-tree
snapshots under `sdk/` can be refreshed with ``--update-vendor``. The
dexterous-hand SDK (`linkerbot-python-sdk`) stays pinned to the vendored copy.

``litearm/assets/`` (~61 MB of URDF/meshes) is not needed by the bench and is
excluded from the fetched copy.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Dict, Optional

ROOT = Path(__file__).resolve().parents[1]

#: name -> (git URL, package directory under src/)
REPOS = {
    "litearm-python": ("https://github.com/nexform-tech/litearm-python.git",
                       "litearm"),
    "litegrip-python": ("https://github.com/nexform-tech/litegrip-python.git",
                        "litegrip"),
}
#: 不随包分发的子目录（相对包目录）。
EXCLUDE = {
    "litearm-python": {"assets", "__pycache__"},
    "litegrip-python": {"__pycache__"},
}


def _git(args, cwd=None) -> str:
    proc = subprocess.run(["git", *args], cwd=str(cwd) if cwd else None,
                          capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)} 失败：{(proc.stderr or proc.stdout).strip()}")
    return proc.stdout.strip()


def _copy_package(src: Path, dest: Path, *, skip: set) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for path in sorted(src.rglob("*")):
        rel = path.relative_to(src)
        if any(part in skip for part in rel.parts):
            continue
        target = dest / rel
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)


def _clone(name: str, url: str, ref: str, work: Path) -> tuple[Path, str]:
    target = work / name
    cmd = ["clone", "--depth", "1", "--quiet"]
    if ref:
        cmd += ["--branch", ref]
    cmd += [url, str(target)]
    _git(cmd)
    commit = _git(["rev-parse", "HEAD"], cwd=target)
    return target, commit


def fetch_latest(dest: Path, *, refs: Optional[Dict[str, str]] = None) -> dict:
    """Clone the default branches into ``dest`` and return version metadata."""
    refs = dict(refs or {})
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    versions = {
        "schema": "nexform.sdk-versions.v1",
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "repos": {},
        "pinned": {"linkerbot-python-sdk": "vendored"},
    }
    with tempfile.TemporaryDirectory(prefix="nexform-sdk-fetch-") as tmp:
        work = Path(tmp)
        for name, (url, package) in REPOS.items():
            repo, commit = _clone(name, url, refs.get(name, ""), work)
            src = repo / "src" / package
            if not src.is_dir():
                raise RuntimeError(f"{name} 缺少 src/{package}")
            _copy_package(src, dest / name / "src" / package,
                          skip=EXCLUDE.get(name, set()))
            license_file = repo / "LICENSE"
            if license_file.is_file():
                shutil.copy2(license_file, dest / name / "LICENSE")
            versions["repos"][name] = {
                "url": url, "commit": commit, "package": package,
            }
            print(f"  {name}: {commit[:8]}")
    (dest / "sdk_versions.json").write_text(
        json.dumps(versions, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    return versions


def update_vendor(versions: dict, *, dest: Path) -> None:
    """Refresh the source-tree snapshots under ``sdk/``."""
    for name in REPOS:
        src = dest / name
        if not src.is_dir():
            continue
        target = ROOT / "sdk" / name
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(src, target)
    vendored = ROOT / "sdk" / "sdk_versions.json"
    vendored.write_text(
        json.dumps(versions, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="拉取 litearm / litegrip 最新 SDK")
    ap.add_argument("--dest", default=str(ROOT / "packaging" / "sdk-cache"))
    ap.add_argument("--litearm-ref", default=os.environ.get(
        "NEXFORM_BENCH_LITEARM_REF", ""))
    ap.add_argument("--litegrip-ref", default=os.environ.get(
        "NEXFORM_BENCH_LITEGRIP_REF", ""))
    ap.add_argument("--update-vendor", action="store_true",
                    help="把拉取结果写回 sdk/（源码运行使用）")
    args = ap.parse_args()

    dest = Path(args.dest).expanduser().resolve()
    print(f"fetching SDKs into {dest}")
    versions = fetch_latest(dest, refs={
        "litearm-python": args.litearm_ref,
        "litegrip-python": args.litegrip_ref,
    })
    print("versions:", dest / "sdk_versions.json")
    if args.update_vendor:
        update_vendor(versions, dest=dest)
        print("updated vendor snapshots under sdk/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
