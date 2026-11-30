from __future__ import annotations

from pathlib import Path

import pytest

from nexform_bench.runner.discover import load_item_file
from nexform_bench.runner.manifest import ManifestError


def _load(tmp_path: Path, body: str):
    path = tmp_path / "item.py"
    path.write_text(body, encoding="utf-8")
    return load_item_file(path)


def test_valid_manifest(tmp_path):
    spec = _load(tmp_path, """
ITEM = {
    "id": "arm.estop",
    "title": "急停",
    "domain": "arm",
    "order": 50,
    "requires": ["stm32"],
    "timeout_s": 120,
    "criteria": {"min_dq": 0.03},
}
def run(ctx):
    return ctx.pass_()
""")
    assert spec.id == "arm.estop"
    assert spec.title == "急停"
    assert spec.requires == ("stm32",)
    assert spec.timeout_s == 120.0
    assert spec.criteria == {"min_dq": 0.03}


def test_missing_item_dict(tmp_path):
    with pytest.raises(ManifestError, match="ITEM"):
        _load(tmp_path, "def run(ctx):\n    pass\n")


def test_bad_id(tmp_path):
    with pytest.raises(ManifestError, match="id"):
        _load(tmp_path, """
ITEM = {"id": "Arm Estop", "title": "x"}
def run(ctx):
    pass
""")


def test_missing_title(tmp_path):
    with pytest.raises(ManifestError, match="title"):
        _load(tmp_path, """
ITEM = {"id": "arm.x"}
def run(ctx):
    pass
""")


def test_unknown_field(tmp_path):
    with pytest.raises(ManifestError, match="未知字段"):
        _load(tmp_path, """
ITEM = {"id": "arm.x", "title": "x", "colour": "red"}
def run(ctx):
    pass
""")


def test_missing_run(tmp_path):
    with pytest.raises(ManifestError, match="run"):
        _load(tmp_path, """
ITEM = {"id": "arm.x", "title": "x"}
""")


def test_bad_timeout(tmp_path):
    with pytest.raises(ManifestError, match="timeout_s"):
        _load(tmp_path, """
ITEM = {"id": "arm.x", "title": "x", "timeout_s": 0}
def run(ctx):
    pass
""")


def test_bad_criteria(tmp_path):
    with pytest.raises(ManifestError, match="criteria"):
        _load(tmp_path, """
ITEM = {"id": "arm.x", "title": "x", "criteria": [1, 2]}
def run(ctx):
    pass
""")
