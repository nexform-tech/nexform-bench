from __future__ import annotations

from pathlib import Path

from conftest import run_child

ITEMS = Path(__file__).resolve().parents[1] / "items"

REAL_ITEMS = [
    "arm.pretest", "arm.home", "arm.estop", "arm.direction",
    "arm.zero_g", "arm.repeat", "arm.motor_zero", "arm.finalizer",
    "ee.gripper_cycles", "ee.hand_cycles", "ee.finalizer",
    "motor.can", "motor.check",
    "service.activate", "service.erase_license",
    "service.flash", "service.identify",
]


def test_real_items_pass_in_fake_mode(tmp_path, env):
    log_dir = tmp_path / "run"
    proc, events = run_child(log_dir, [ITEMS], REAL_ITEMS, env, "--fake",
                             timeout=120)
    assert proc.returncode == 0, proc.stderr
    ends = {e["item"]: e for e in events
            if e.get("t") == "item_end" and e.get("item")}
    assert set(ends) == set(REAL_ITEMS)
    for item_id in REAL_ITEMS:
        assert ends[item_id]["status"] == "pass", (item_id, ends[item_id])
    assert [e for e in events if e.get("t") == "run_end"][0]["ok"] is True
