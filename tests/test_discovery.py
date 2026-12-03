from __future__ import annotations

from pathlib import Path

from nexform_bench.runner.discover import discover


BODY = """
ITEM = {{"id": "{id}", "title": "{title}", "order": {order}}}
def run(ctx):
    return ctx.pass_()
"""


def _item(path: Path, item_id: str, title: str = "x", order: int = 100) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(BODY.format(id=item_id, title=title, order=order),
                    encoding="utf-8")


def test_overlay_later_dir_wins(tmp_path):
    base = tmp_path / "items"
    local = tmp_path / "items_local"
    _item(base / "a.py", "demo.a", "base")
    _item(local / "a.py", "demo.a", "local")

    result = discover([base, local])
    assert result.specs["demo.a"].title == "local"
    assert len(result.shadows) == 1
    assert result.shadows[0]["overridden_by"].endswith("items_local/a.py")


def test_invalid_item_does_not_stop_others(tmp_path):
    root = tmp_path / "items"
    _item(root / "good.py", "demo.good", order=1)
    (root / "bad.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    (root / "_skip.py").write_text("raise RuntimeError('never')\n", encoding="utf-8")

    result = discover([root])
    assert "demo.good" in result.specs
    assert len(result.errors) == 1
    assert "boom" in result.errors[0]["error"]


def test_order_sorted(tmp_path):
    root = tmp_path / "items"
    _item(root / "b.py", "demo.b", order=20)
    _item(root / "a.py", "demo.a", order=10)
    result = discover([root])
    assert [s.id for s in result.ordered()] == ["demo.a", "demo.b"]


def test_fixture_items_load():
    fixture_items = (Path(__file__).resolve().parents[1]
                     / "tests" / "fixtures" / "items")
    result = discover([fixture_items])
    assert not result.errors
    assert {"demo.hello", "demo.simulated_motion",
            "demo.finalizer"} <= set(result.specs)


def test_every_item_has_description_and_docstring():
    import ast

    demo_items = Path(__file__).resolve().parents[1] / "items"
    result = discover([demo_items])
    assert not result.errors, result.errors
    for spec in result.ordered():
        assert spec.description, f"{spec.id} 缺少 ITEM['description']"
        tree = ast.parse(Path(spec.path).read_text(encoding="utf-8"))
        assert ast.get_docstring(tree), f"{spec.id} 缺少模块文档字符串"
