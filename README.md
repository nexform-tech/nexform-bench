English | [简体中文](README.zh-CN.md)

NexForm Bench is the factory outgoing test bench for NexForm products. Operators sign in, select test items, order them, and run them; every run is written to a local ledger and log store, then uploaded to the production server. **Each test item is a standalone Python file**, so tests can be added, replaced or reordered without touching the host.

# NexForm Bench

This repository is a clean rewrite of [`litearm-production-host`](https://github.com/nexform-tech/litearm-production-host). The old repository is a behavior reference only.

## Implemented

- **Login**: reuses the proven `/api/v1` client, login dialog and local mock server.
- **Select scripts**: check the items to run in the main window.
- **Ordering**: move items up/down; row order is execution order.
- **Runner**: one subprocess per run; an item exception fails only that item, while timeout/stop/e-stop aborts the run and fires safety callbacks.
- **Logs**: `date / run id` directories with `run.json`, `events.jsonl`, `console.log`, and `items/NN_<item>.log`.
- **Fault monitor**: during a stress run the item side samples arm state and streams it to the **Fault** tab (axis, reason, action); the tab opens automatically on a new fault and keeps the last snapshot after the run ends.
- **Run history**: filter the local ledger by date, item, script fragment and result; jump to the run directory.
- **Upload**: local-first, retry with backoff, idempotent.
- **Deployment check**: `--check` validates item manifests, SDK origins and writable directories.

Test-item skeletons cover the arm, gripper, dexterous hand and single motors. The hardware layer uses only
`litearm-python`, `litegrip-python` and the LinkerHand SDK.

## Install

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -e ".[test]"
```

## Usage

```bash
nexform-bench                  # normal start (server from config/bench.yaml)
nexform-bench --check          # deployment self-check only
nexform-bench --mock           # local mock auth + real hardware
nexform-bench --fake           # no hardware, local mock server
nexform-bench-items            # list test items
pytest                         # framework, contract and end-to-end tests
```

Without installing:

```bash
PYTHONPATH=src python -m nexform_bench --fake     # account tester / litearm123
```

## Adding a test item

Place a `.py` under `items/` (or the field overlay `items_local/`):

```python
ITEM = {
    "id": "arm.estop",
    "title": "Software e-stop + reset",
    "domain": "arm",
    "order": 30,
    "requires": ["stm32"],
    "description": "Trigger an e-stop during motion; check latch and settling.",
    "timeout_s": 120,
    "test_item": "arm.full.bare",
    "criteria": {"tail_eps": 0.01},
}

def run(ctx):
    ctx.info("start")
    if not ctx.confirm("Is the physical e-stop reachable?"):
        return ctx.fail("operator cancelled")
    ctx.on_safety_stop(lambda reason: ctx.warn(f"safety stop: {reason}"))
    ctx.sleep(0.5)
    return ctx.pass_("done", data={"tail_dq": 0.0})
```

- An item in `items_local/` with the same `id` overrides `items/`, so upgrades do not erase field changes.
- Do not touch hardware at import time (items are imported during discovery); hardware work belongs in `run(ctx)`.
- Do not import PyQt5; ask the operator through `ctx.confirm` / `ctx.choose`.
- Do not disable the arm at item end; the finalizer item owns parking and release.
- Put criterion defaults in `ITEM["criteria"]`; override them in `config/criteria.yaml`.

See [Authoring test items](docs/item-authoring.md) for the full contract.

## Hardware and SDKs

Hardware parameters live in `config/hardware.yaml`; criterion overrides in `config/criteria.yaml`; items this station does not support are disabled by `disabled_items` (glob) in `config/bench.yaml`.

⚠ This machine has two repositories named `litegrip`; a bare `import` resolves to the old one.
`sdk_paths` pins the canonical repositories, and the shared layer asserts that the imported
`__file__` is under one of them. Each item's run log records the SDK origin.

## Log layout

```text
logs/
  2026-11-29/
    20261129-101500-ab12/
      run.json            run record (atomic write)
      run_meta.json       environment snapshot: items/criteria/hardware/platform
      events.jsonl        structured events (ts / item / script)
      console.log         item stdout/stderr
      items/
        00_arm.estop.log  complete per-item log (start/end/data/logs/progress)
      traces/             sample/evidence files written by items
  index.jsonl           index: date / run / operator / items / scripts / result
```

## Known gaps

- **Real-hardware verification (2026-11-30)**: the seven arm items pass on the real arm (`Litearm1.12.3-7J`); end-effector and single-motor items are unverified because this station has no such hardware (disabled by default via `disabled_items`).
- **Zeroing**: `litearm-python` has no zeroing command; do it at a preceding station, or bring back the raw-CAN zero path.
- **Joint full range / aging**: they need motion trajectories and are not split into items yet.
- **Motor identity / parameter comparison**: `litegrip.can` `read_param` can cover it; `save_params` writes flash and is irreversible, so it is not automated.
- **Criterion calibration**: `arm.repeat` `max_range_rad` and gripper `min_stroke_mm` are placeholders until measured on the real machine.
- **Upload granularity**: one record per run; per-item records require registering a `testItem` on the server first.

## Documentation

- [Documentation index](docs/index.md)
- [Architecture](docs/architecture.md)
- [Authoring test items](docs/item-authoring.md)
- [Setup](docs/setup.md)

## License

Internal NexForm repository; not for public distribution.
