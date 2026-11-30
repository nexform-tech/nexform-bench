# -*- coding: utf-8 -*-
"""测试项清单：一个 Python 文件里的 `ITEM` 字典 + `run(ctx)` 函数。

测试项文件是**数据**，不是上位机代码：现场可以直接改、可以单独运行，
框架只依赖这里的字段，不认识任何具体测试。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, List, Optional, Tuple

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
_ALLOWED_KEYS = {
    "id", "title", "domain", "order", "requires", "description",
    "timeout_s", "test_item", "manual_judgement", "criteria",
}


class ManifestError(ValueError):
    """测试项清单不合法。消息要能直接给现场看。"""


@dataclass(frozen=True)
class ItemSpec:
    id: str
    title: str
    path: str
    domain: str = "generic"
    order: int = 100
    requires: Tuple[str, ...] = ()
    description: str = ""
    timeout_s: Optional[float] = None
    test_item: str = ""
    manual_judgement: bool = False
    criteria: Dict[str, Any] = field(default_factory=dict)
    source: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "path": self.path,
            "domain": self.domain,
            "order": self.order,
            "requires": list(self.requires),
            "description": self.description,
            "timeout_s": self.timeout_s,
            "test_item": self.test_item,
            "manual_judgement": self.manual_judgement,
            "criteria": dict(self.criteria),
            "source": self.source,
        }


def _str_list(raw: Any, field_name: str, path: Path) -> Tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raise ManifestError(f"{path}: ITEM[{field_name!r}] 应为字符串列表")
    out: List[str] = []
    for item in raw:
        text = str(item).strip()
        if not text:
            raise ManifestError(f"{path}: ITEM[{field_name!r}] 含空项")
        out.append(text)
    return tuple(out)


def spec_from_module(module: ModuleType, path: Path, source: str = "") -> ItemSpec:
    """从已导入的模块取出清单并校验。"""
    manifest = getattr(module, "ITEM", None)
    if not isinstance(manifest, dict):
        raise ManifestError(f"{path}: 缺少顶层 ITEM 字典")
    unknown = set(manifest) - _ALLOWED_KEYS
    if unknown:
        raise ManifestError(
            f"{path}: ITEM 含未知字段 {sorted(unknown)}；"
            f"可用字段 {sorted(_ALLOWED_KEYS)}")

    item_id = str(manifest.get("id") or "").strip()
    if not _ID_RE.match(item_id):
        raise ManifestError(
            f"{path}: ITEM['id'] 不合法（{item_id!r}）；"
            "只能用小写字母、数字、点、下划线、短横线，最长 64")

    title = str(manifest.get("title") or "").strip()
    if not title:
        raise ManifestError(f"{path}: ITEM['title'] 不能为空")

    run_fn = getattr(module, "run", None)
    if not callable(run_fn):
        raise ManifestError(f"{path}: 缺少 run(ctx) 函数")

    timeout_raw = manifest.get("timeout_s")
    timeout_s: Optional[float] = None
    if timeout_raw is not None:
        try:
            timeout_s = float(timeout_raw)
        except (TypeError, ValueError) as exc:
            raise ManifestError(f"{path}: ITEM['timeout_s'] 应为秒数") from exc
        if timeout_s <= 0:
            raise ManifestError(f"{path}: ITEM['timeout_s'] 必须大于 0")

    try:
        order = int(manifest.get("order", 100))
    except (TypeError, ValueError) as exc:
        raise ManifestError(f"{path}: ITEM['order'] 应为整数") from exc

    domain = str(manifest.get("domain") or "generic").strip() or "generic"
    criteria = manifest.get("criteria") or {}
    if not isinstance(criteria, dict):
        raise ManifestError(f"{path}: ITEM['criteria'] 应为字典（判据名 → 默认值）")
    for name, value in criteria.items():
        if not isinstance(name, str) or not name.strip():
            raise ManifestError(f"{path}: ITEM['criteria'] 的判据名不能为空")
        if not isinstance(value, (int, float, bool, str, type(None), list)):
            raise ManifestError(
                f"{path}: 判据 {name!r} 的默认值类型不支持（{type(value).__name__}）")

    return ItemSpec(
        id=item_id,
        title=title,
        path=str(path),
        domain=domain,
        order=order,
        requires=_str_list(manifest.get("requires"), "requires", path),
        description=str(manifest.get("description") or "").strip(),
        timeout_s=timeout_s,
        test_item=str(manifest.get("test_item") or "").strip(),
        manual_judgement=bool(manifest.get("manual_judgement", False)),
        criteria=dict(criteria),
        source=source,
    )


@dataclass
class Discovery:
    """发现结果：按 id 去重后的清单 + 全部错误（不能静默丢）。"""

    specs: Dict[str, ItemSpec] = field(default_factory=dict)
    errors: List[dict] = field(default_factory=list)
    shadows: List[dict] = field(default_factory=list)

    def ordered(self) -> List[ItemSpec]:
        return sorted(self.specs.values(), key=lambda s: (s.order, s.id))

    def as_dict(self) -> dict:
        return {
            "items": [s.to_dict() for s in self.ordered()],
            "errors": list(self.errors),
            "shadows": list(self.shadows),
        }
