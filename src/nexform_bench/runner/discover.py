# -*- coding: utf-8 -*-
"""测试项发现：扫描若干目录，导入每个 `.py`，读 `ITEM` 清单。

目录按配置顺序扫描，**后扫描的优先**（现场覆盖层 `items_local/` 放在最后），
被覆盖的项记进 `shadows`，不静默丢弃。
"""
from __future__ import annotations

import hashlib
import importlib.util
import sys
import traceback
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Iterator, List

from .manifest import Discovery, ManifestError, spec_from_module


def iter_item_files(directory: Path) -> Iterator[Path]:
    root = Path(directory)
    if not root.is_dir():
        return
    for path in sorted(root.rglob("*.py")):
        if path.name.startswith("_"):
            continue
        if any(part.startswith("_") for part in path.relative_to(root).parts[:-1]):
            continue
        yield path


@contextmanager
def _prepend_sys_path(*directories: Path):
    added = []
    for directory in directories:
        text = str(directory)
        if text and text not in sys.path:
            sys.path.insert(0, text)
            added.append(text)
    try:
        yield
    finally:
        for text in added:
            try:
                sys.path.remove(text)
            except ValueError:
                pass


def load_module(path: Path, extra_paths=()):
    """按文件路径导入测试项模块；同名文件不会互相污染 sys.modules。"""
    path = Path(path).resolve()
    digest = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:12]
    name = f"nexform_bench_item_{digest}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ManifestError(f"{path}: 无法作为 Python 模块加载")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        with _prepend_sys_path(*(Path(p) for p in extra_paths), path.parent):
            spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def load_item_file(path: Path, source: str = ""):
    extra = [source] if source else []
    module = load_module(path, extra_paths=extra)
    return spec_from_module(module, Path(path).resolve(), source=source)


def discover(directories: Iterable[Path]) -> Discovery:
    """扫描所有目录。导入失败也记错误，不中断其他项的发现。"""
    result = Discovery()
    for directory in directories:
        directory = Path(directory)
        for path in iter_item_files(directory):
            try:
                spec = load_item_file(path, source=str(directory))
            except ManifestError as exc:
                result.errors.append({"path": str(path), "error": str(exc)})
                continue
            except BaseException as exc:          # noqa: BLE001 —— 导入期任何异常
                result.errors.append({
                    "path": str(path),
                    "error": f"导入失败：{exc.__class__.__name__}: {exc}",
                    "traceback": traceback.format_exc(),
                })
                continue
            old = result.specs.get(spec.id)
            if old is not None:
                result.shadows.append({
                    "id": spec.id,
                    "overridden_from": old.path,
                    "overridden_by": spec.path,
                })
            result.specs[spec.id] = spec
    return result


def files_for(discovery: Discovery) -> List[str]:
    return [spec.path for spec in discovery.ordered()]
