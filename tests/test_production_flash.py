# -*- coding: utf-8 -*-
"""固件烧录的文件与地址校验（不调用 pyocd）。"""
from __future__ import annotations

import struct
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from nexform_bench.production import flash  # noqa: E402


def test_check_firmware_file_accepts_bin_hex_elf(tmp_path):
    bin_path = tmp_path / "fw.bin"
    bin_path.write_bytes(b"\x00" * 32)
    parsed = flash.check_firmware_file(bin_path)
    assert parsed.is_bin and parsed.size == 32

    hex_path = tmp_path / "fw.hex"
    hex_path.write_text(":00000001FF\n", encoding="utf-8")
    assert not flash.check_firmware_file(hex_path).is_bin


def test_check_firmware_file_rejects_invalid(tmp_path):
    with pytest.raises(ValueError):
        flash.check_firmware_file(tmp_path / "missing.bin")

    text = tmp_path / "fw.txt"
    text.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError):
        flash.check_firmware_file(text)

    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    with pytest.raises(ValueError):
        flash.check_firmware_file(empty)


def test_vector_table_warnings():
    good = struct.pack("<II", 0x24000000, 0x08000101)
    assert flash.vector_table_warnings(good) == []

    bad = struct.pack("<II", 0x10000000, 0x20000000)
    warnings = flash.vector_table_warnings(bad)
    assert len(warnings) == 2


def test_check_address():
    assert flash.check_address("0x08000000") == 0x08000000
    with pytest.raises(ValueError):
        flash.check_address("0x20000000")


def test_run_pyocd_stop_terminates_process():
    ctx = SimpleNamespace(info=lambda *_a: None, warn=lambda *_a: None)

    def should_stop():
        raise RuntimeError("stop requested")

    with pytest.raises(RuntimeError):
        flash.run_pyocd(
            ctx, [sys.executable, "-c", "import time; time.sleep(5)"],
            should_stop=should_stop)
