#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建独立二进制（PyInstaller onefile，Linux amd64 优先）。

用法::

    python packaging/build.py
    NEXFORM_BENCH_VERSION=0.2.0 python packaging/build.py

产物::

    packaging/dist/nexform-bench                         # 原始 onefile
    packaging/dist/nexform-bench-<ver>-linux-amd64       # 发布用命名
    packaging/dist/SHA256SUMS-linux-amd64

依赖：`pip install -e . pyinstaller pyocd`；SDK 源码已随仓在 `sdk/`。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = Path(__file__).with_name("nexform-bench.spec")
DIST = ROOT / "packaging" / "dist"
WORK = ROOT / "packaging" / "build"
SDK_CACHE = ROOT / "packaging" / "sdk-cache"
APP_NAME = "nexform-bench"


def platform_tag() -> str:
    system = platform.system().lower()
    os_tag = {"linux": "linux", "windows": "windows",
              "darwin": "macos"}.get(system, system)
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64",
            "arm64": "arm64"}.get(machine, machine)
    return f"{os_tag}-{arch}"


def resolve_version(explicit: str = "") -> str:
    raw = (explicit or os.environ.get("NEXFORM_BENCH_VERSION") or "").strip()
    if raw:
        return raw[1:] if raw.startswith("v") else raw
    try:
        import tomllib
        with open(ROOT / "pyproject.toml", "rb") as fh:
            return str(tomllib.load(fh)["project"]["version"])
    except Exception:                            # noqa: BLE001
        return "0.0.0+dev"


def prepare_sdks() -> dict:
    """每次构建都从 GitHub 拉取 litearm / litegrip 最新源码。

    `NEXFORM_BENCH_SKIP_SDK_FETCH=1` 时退回仓内快照（离线构建）。
    """
    if os.environ.get("NEXFORM_BENCH_SKIP_SDK_FETCH", "").strip() in (
            "1", "true", "yes", "on"):
        print("WARN: 跳过 SDK 拉取，使用仓内快照")
        return {}
    from fetch_sdks import fetch_latest

    versions = fetch_latest(SDK_CACHE)
    os.environ["NEXFORM_BENCH_SDK_LITEARM"] = str(
        SDK_CACHE / "litearm-python" / "src" / "litearm")
    os.environ["NEXFORM_BENCH_SDK_LITEGRIP"] = str(
        SDK_CACHE / "litegrip-python" / "src" / "litegrip")
    os.environ["NEXFORM_BENCH_SDK_VERSIONS"] = str(
        SDK_CACHE / "sdk_versions.json")
    return versions


def check_inputs() -> None:
    try:
        import PyInstaller  # noqa: F401
    except Exception as exc:                     # noqa: BLE001
        raise SystemExit(
            "缺少 PyInstaller：先运行 `python -m pip install pyinstaller`") from exc
    for env_name, name, package in (
            ("NEXFORM_BENCH_SDK_LITEARM", "litearm-python", "litearm"),
            ("NEXFORM_BENCH_SDK_LITEGRIP", "litegrip-python", "litegrip")):
        path = Path(os.environ.get(env_name)
                    or ROOT / "sdk" / name / "src" / package)
        if not path.is_dir():
            raise SystemExit(f"缺少 SDK：{path}")
    linker = ROOT / "sdk" / "linkerbot-python-sdk" / "src"
    if not linker.is_dir():
        raise SystemExit(f"缺少内置灵巧手 SDK：{linker}")
    identify = ROOT / "vendor" / "identify" / "10_identify"
    if not identify.is_file():
        raise SystemExit(f"缺少参数辨识工具：{identify}")


def run_pyinstaller() -> Path:
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
           "--distpath", str(DIST), "--workpath", str(WORK), str(SPEC)]
    print("+", " ".join(cmd))
    subprocess.run(cmd, cwd=ROOT, check=True)
    bundle = DIST / (APP_NAME + (".exe" if os.name == "nt" else ""))
    if not bundle.is_file():
        raise SystemExit(f"PyInstaller 没有产出文件：{bundle}")
    return bundle


def smoke(exe: Path) -> None:
    """冻结产物跑一次 --check；失败就把构建判失败。

    构建机没有机械臂，给自检一份临时硬件配置，把 `arm.port` 指到 `/dev/null`
    （存在即可），SDK 仍用包内 `sdk/` 校验。
    """
    with tempfile.TemporaryDirectory(prefix="nexform-smoke-") as tmp:
        hw = Path(tmp) / "hardware.yaml"
        hw.write_text(
            "sdk_paths:\n"
            "  - sdk/litearm-python/src\n"
            "  - sdk/litegrip-python/src\n"
            "  - sdk/linkerbot-python-sdk/src\n"
            "arm:\n"
            "  port: /dev/null\n",
            encoding="utf-8")
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["NEXFORM_BENCH_DATA"] = tmp
        env["NEXFORM_BENCH_HW_CONFIG"] = str(hw)
        print("+ smoke:", exe, "--check")
        proc = subprocess.run([str(exe), "--check"], cwd=str(exe.parent),
                              env=env, timeout=240)
        if proc.returncode != 0:
            raise SystemExit(f"打包产物自检失败（退出码 {proc.returncode}）")
        print("+ smoke:", exe, "--run-identify --help")
        proc = subprocess.run([str(exe), "--run-identify", "--help"],
                              cwd=str(exe.parent), env=env, timeout=60,
                              stdout=subprocess.DEVNULL)
    if proc.returncode != 0:
        raise SystemExit(f"内置 10_identify 自检失败（退出码 {proc.returncode}）")


def main() -> int:
    ap = argparse.ArgumentParser(description="构建 NexForm Bench 独立二进制")
    ap.add_argument("--version", default="", help="版本号；默认取环境变量或 pyproject")
    ap.add_argument("--no-smoke", action="store_true", help="构建后不跑 --check")
    args = ap.parse_args()

    versions = prepare_sdks()
    check_inputs()
    version = resolve_version(args.version)
    tag = platform_tag()
    print(f"version: {version}   platform: {tag}")
    if versions:
        for name, info in versions.get("repos", {}).items():
            print(f"  sdk {name}: {info.get('commit', '')[:8]}")

    DIST.mkdir(parents=True, exist_ok=True)
    exe = run_pyinstaller()
    if not args.no_smoke:
        smoke(exe)

    named = DIST / f"{APP_NAME}-{version}-{tag}"
    shutil.copy2(exe, named)
    digest = hashlib.sha256(named.read_bytes()).hexdigest()
    checksums = DIST / f"SHA256SUMS-{tag}"
    checksums.write_text(f"{digest}  {named.name}\n", encoding="utf-8")
    print(f"artifact: {named} ({named.stat().st_size / 1048576:.1f} MiB)")
    print(f"checksums: {checksums}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
