English | [简体中文](item-authoring.zh-CN.md)

This guide explains how to write, debug and ship a test item. It is written for test developers and field maintainers.

# Authoring test items

## Files and discovery

- One test item = one `.py` file under `items/`, grouped by domain (`arm/`, `ee/`, `motor/`).
- `items_local/` is the field overlay: an item with the same `id` overrides `items/`, so upgrades never erase field changes.
- Files and directories whose names start with `_` are skipped; shared code lives in `items/_common/`.
- The host shows each script **directory as a tab** (`arm`, `ee`, `motor`, ...); tabs are derived dynamically, so moving a file to another directory moves it to that tab.
- Discovery **imports** each file, so the top level must not touch hardware, show dialogs or block.

```text
items/
  _common/bench_hw.py     # shared hardware sessions (underscore = not an item)
  arm/010_pretest.py
  arm/030_estop.py
  ee/010_gripper_cycles.py
  motor/010_can.py
```

## Manifest `ITEM`

| Field | Required | Meaning |
| --- | --- | --- |
| `id` | yes | Stable identifier: lowercase letters, digits, `.`, `_`, `-`; max 64; same id overrides |
| `title` | yes | Display name |
| `domain` | no | Group, default `generic` |
| `order` | no | Initial list order, default 100; the UI can reorder |
| `requires` | no | Resource declaration (e.g. `["stm32"]`) |
| `description` | no | Tooltip |
| `timeout_s` | no | Per-item timeout; on expiry safety callbacks fire and the run aborts |
| `test_item` | no | Server `testItem` this item maps to on upload |
| `criteria` | no | Criterion defaults: name → value |
| `manual_judgement` | no | Whether the item depends on operator judgement (metadata only) |

## Entry point `run(ctx)`

```python
def run(ctx):
    if not ctx.confirm("E-stop reachable, area clear?"):
        return ctx.fail("operator cancelled")
    ...
    return ctx.pass_("done", data={"tail_dq": 0.0})
```

Return values:

- `ctx.pass_(detail="", data={})`
- `ctx.fail(detail, data={})`
- `ctx.skip(reason)` — raises; use when preconditions are missing
- `bool`, `dict` or `None` (`None` means pass)

## `ctx` API

| Method | Meaning |
| --- | --- |
| `ctx.info / ok / warn / error(text)` | Write a run log line with a level |
| `ctx.progress(frac, text)` | Progress and message |
| `ctx.emit_event(kind, **fields)` | Structured event for the host (e.g. hardware state snapshots) |
| `ctx.confirm(question, default=False)` | Yes/no dialog in the host |
| `ctx.choose(question, choices, default=None)` | Single choice |
| `ctx.verdict(question)` | Pass/fail |
| `ctx.sleep(seconds)` | **Interruptible** sleep; raises `ItemAborted` on stop |
| `ctx.check_abort()` | Explicitly check for stop |
| `ctx.criteria(name, default)` | Read a criterion (field override wins) |
| `ctx.put(key, value)` / `ctx.get(key)` | Cross-item artifacts |
| `ctx.on_safety_stop(fn)` / `ctx.clear_safety_stop()` | Register/unregister the safety callback |
| `ctx.fake` / `ctx.dry_run` | Offline mode flags |
| `ctx.run_dir` | This run's directory; write traces/evidence here (`None` possible) |

The `ctx.on_safety_stop` callback runs on the **control thread**, may be called more than once, and must be idempotent. A callback registered after a stop receives the stop reason immediately.

## Criteria

- Defaults live in `ITEM["criteria"]`.
- Field overrides live in `config/criteria.yaml`:

```yaml
arm.estop:
  tail_eps: 0.02
```

- Read them with `ctx.criteria("tail_eps", 0.01)`.
- Without measured data, pick a **conservative** (loose) value and note it in `description` as pending calibration.

## Hardware sessions

Shared layer `items/_common/bench_hw.py`:

```python
from _common import bench_hw as hw

with hw.arm_session(ctx, enable=True) as arm:
    q = hw.q_of(arm)
    arm.movej(q, speed=0.2)
```

| Session | SDK | Notes |
| --- | --- | --- |
| `arm_session(ctx, enable=True)` | litearm-python | Opens STM32, registers the e-stop callback |
| `gripper_session(ctx)` | litegrip-python | Connects, loads calibration, enables; refuses to move uncalibrated |
| `hand_session(ctx)` | LinkerHand SDK | Bypasses the heavy top-level `__init__` |
| `motor_bus(ctx)` | litegrip.can | Single motor/CAN; registers a disable callback |

- The end-effector IMU is not a session: `items/_common/imu.py` provides the
  WitMotion USB driver and calibration math, used only by `arm.direction`.
  `numpy` is needed only when `imu.enabled` is true.
- `config/hardware.yaml` `sdk_paths` pins the SDK sources; imports assert `__file__`.
- The actual SDK paths are recorded in every run log.
- Hardware parameters (port, IDs, calibration, poses, motion amplitudes) live in `config/hardware.yaml`. When configuration is missing, `ctx.skip` — **never guess**.

## Safety rules

1. Do **not** disable the arm at item end; the finalizer owns homing and holding.
2. Prefer gravity-neutral joints (J1) for e-stop tests.
3. The host asks **once when the run starts** (area clear, arm fixed, e-stop at hand). Items should not repeat that. Irreversible or destructive actions (flash writes, sector erase, motor zero) still need their own confirmation.
4. Use `ctx.sleep`, never `time.sleep`, for long waits.
5. Callbacks must be idempotent and must not block.

## Running one item standalone

Every item file is itself an executable script; no host or runner needed:

```bash
python items/arm/030_estop.py --fake           # no hardware
python items/arm/030_estop.py --yes            # real hardware, auto-confirm
python items/arm/030_estop.py --yes --set tail_eps=0.02
python items/arm/030_estop.py --run-dir /tmp/j2
```

- `ctx` behaves exactly as it does in the host (criteria merge, operator questions, safety callbacks, `ctx.run_dir`).
- `--set` overrides criteria already declared by the item; unknown keys warn.
- The default run directory is `logs/standalone/<stamp>_<id>/`.
- `--info` prints the item description (all `ITEM` fields, docstring and current criteria) and exits.
- Ctrl-C / SIGTERM fires the item's registered safety callbacks.

## Logs and documentation

Every test item must have:

- `ITEM["description"]`: the one-line description shown by the host and `--info`;
- a module docstring: purpose, motion, criteria, safety notes (`--info` prints it);
- **criterion check logs**: every criterion prints "measured value vs limit → PASS/FAIL".

A standalone run writes `logs/standalone/<stamp>_<id>/`:

```text
console.log     complete human-readable log (description, criteria, every ctx log, result)
events.jsonl    structured events (ts / level / text)
result.json     result record (manifest, criteria, data, duration, mode)
traces/         sample/evidence files written by the item (e.g. J2 traces)
```

A host run writes `logs/<date>/<run-id>/`:

```text
run.json          run record
run_meta.json     environment snapshot: items, criteria, hardware config, Python/platform, argv
events.jsonl      all structured events
console.log       subprocess stdout/stderr
items/NN_<item>.log  complete per-item log (start/end with data, every log line, progress)
traces/           evidence files written by items
```

The per-item log is generated by the protocol layer: any `ctx.log/info/warn/error`
lands in the file, and progress plus result data are added automatically.

## Running one item through the runner

```bash
# No hardware
PYTHONPATH=src python -m nexform_bench.runner.child \
  --run-id dev --log-dir /tmp/dev --items-dir items --fake \
  --items arm.estop

# Full logic with the fake SDK (no short-circuit)
NEXFORM_BENCH_SDK_PATHS=$PWD/tests/fakesdk \
NEXFORM_BENCH_HW_CONFIG=/tmp/hardware.yaml \
NEXFORM_BENCH_AUTO_CONFIRM=1 \
PYTHONPATH=src python -m nexform_bench.runner.child \
  --run-id dev --log-dir /tmp/dev --items-dir items \
  --items arm.estop --criteria-file /tmp/criteria.yaml
```

`NEXFORM_BENCH_AUTO_CONFIRM=1` is test-only: it answers operator questions automatically.

## Common mistakes

- Importing a hardware SDK at module top level and connecting — discovery hangs.
- Returning an unsupported type — the item fails, and the log names the type.
- Using `time.sleep` for long waits — the item cannot release on stop.
- Hard-coding thresholds — field changes belong in `criteria.yaml`.
- Importing `litegrip` directly instead of going through `bench_hw` — you may get the stale local copy.
