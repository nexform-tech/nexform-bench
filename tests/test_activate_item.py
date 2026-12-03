# -*- coding: utf-8 -*-
"""service.activate 的配置自包含约束（issue #6）。

单文件版的数据根是临时解包目录，不能要求现场往里面放
``config/production.yaml``；激活项必须自带激活地址与联系人。
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from nexform_bench.production.license import build_request, validate_contact

REPO = Path(__file__).resolve().parents[1]
ITEM_PATH = REPO / "items" / "service" / "010_activate.py"
FAKE_UID = "00112233445566778899aabb"


def _load_item():
    spec = importlib.util.spec_from_file_location("activate_item", ITEM_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_embedded_contact_passes_form_validation():
    module = _load_item()
    contact = validate_contact(module.CONTACT)
    assert contact["name"] and contact["phone"]
    assert contact["email"] and contact["region"]


def test_build_request_works_without_any_config_file():
    module = _load_item()
    request = build_request({
        "uid": FAKE_UID,
        "contact": module.CONTACT,
        "consent": {"granted": True},
        "diagnostics": module.DIAGNOSTICS,
    })
    assert request["uid"] == FAKE_UID
    assert request["contact"]["organization"]


def test_item_does_not_load_production_yaml():
    text = ITEM_PATH.read_text(encoding="utf-8")
    assert "load_production_config" not in text
    assert "nexform_bench.production.config" not in text
    module = _load_item()
    assert "config" not in module.ITEM["criteria"]


def test_report_adapter_supports_enable_precheck():
    """bench 的 ItemContext 没有 step()，必须经 _Report 适配后再交给 precheck。"""
    from nexform_bench.production.precheck import ensure_disabled

    module = _load_item()

    class Ctx:
        def __init__(self):
            self.lines = []

        def info(self, text):
            self.lines.append(("info", text))

        def ok(self, text):
            self.lines.append(("ok", text))

        def warn(self, text):
            self.lines.append(("warn", text))

        def error(self, text):
            self.lines.append(("error", text))

        def confirm(self, prompt, default=False):
            return default

    class State:
        enabled = False

    class Arm:
        def get_state(self, refresh=False, timeout=1.0):
            class Msg:
                value = State()
            return Msg()

    ctx = Ctx()
    steps = module._Steps(ctx)
    assert ensure_disabled(module._Report(ctx, steps), Arm(),
                           disable=False) is True
    assert any(row["name"] == "使能预检" for row in steps.rows)
