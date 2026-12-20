English | [简体中文](README.zh-CN.md)

NexForm Bench is the factory outgoing test bench for NexForm products. Operators sign in, select test items, order them, and run them; every run is written to a local ledger and log store, then uploaded to the production server. **Each test item is a standalone Python file**, so tests can be added, replaced or reordered without touching the host.

# NexForm Bench

This repository is a clean rewrite of [`litearm-production-host`](https://github.com/nexform-tech/litearm-production-host). The old repository is a behavior reference only.

## Implemented

- **Login**: reuses the proven `/api/v1` client, login dialog and local mock server.
- **Arm serial**: each run requires an arm serial number, typed manually or entered with a barcode scanner (the scanner acts as a keyboard); the number is written to `run.json`, the index, the upload metadata and run history.
- **Select scripts**: check the items to run; each script directory becomes its own **tab** (dynamic groups, tab name = directory name; no hard-coded groups). **Start runs only the checked items in the current tab**; every tab starts with all enabled items checked. Items marked not enabled stay unchecked by default, but the operator can tick their checkbox to force them into this run. **Select all / deselect all** apply to every tab; select all also ticks not-enabled items (as manual enable).
- **Ordering**: move items up/down; row order is execution order.
- **Runner**: one subprocess per run; an item exception fails only that item, while timeout/stop/e-stop aborts the run and fires safety callbacks.
- **Logs**: `date / run id` directories with `run.json`, `events.jsonl`, `console.log`, and `items/NN_<item>.log`.
- **Fault monitor**: during a stress run the item side samples arm state and streams it to the **Fault** tab (axis, reason, action); the tab opens automatically on a new fault and keeps the last snapshot after the run ends.
- **Direction check (manual confirmation)**: `arm.direction` nudges one joint at a time (default 20°; speed follows the global UI "motion speed" / `arm.speed`), waits for the arm to settle, and keeps one dialog open throughout the check showing a live URDF model rendered from the measured joint angles; once settled the judgment buttons are enabled (correct / reversed / retry this joint / abort). The encoder still checks for no-move and crosstalk. The DXL360S Bluetooth inclinometer and end-effector IMU are no longer used.
- **Dynamics identification**: `arm.identify` runs the external `10_identify` (path under `identify.tool` in `config/hardware.yaml`) before the zero-g item, stores the 96-parameter result under the run's `identify/` directory, writes it into the firmware RAM, then persists it with `save_params()` (0x25); `identify/SN_*.yaml` is also queued as a **separate upload record** (`schema=nexform.bench.identify.v1`, raw = gzip of the YAML); the identified parameters are additionally emitted as an `identify_params` event in `events.jsonl` and uploaded with the run log.
- **Run lifecycle (activate / erase license)**: before the first item every real run activates the board in-process (read `0x2F` → obtain a credential → write `0x3F` → read back); after the last item (also on stop/e-stop) it runs `erase_license.py` (`0x15` into DFU → erase sector 6 → reset → reconnect and check `state == 0`). Both hooks run in-process with no external checkout: configure `lifecycle.activation` / `lifecycle.erase` in `config/hardware.yaml`; cloud credentials come from `config/production.yaml` (copy `production.yaml.example` and fill the contact; next to the executable for a frozen build), or use `license_file` offline. The DFU erase uses the bundled pyusb + libusb; on Linux the operator needs a one-time udev rule for `0483:df11` (the error message prints the exact commands). `--fake` / `--dry-run` skip both. The erase step disables the arm first, so it can sag. The top bar also has manual **Activate** and **Erase** buttons (enabled when idle and not in fake mode).
- **End-effector mass and COM**: `end_effector.mass_kg` / `com_m` in `config/hardware.yaml` are written to the firmware (`0x28` items 4/5) after every arm session connects. An empty `mass_kg` leaves the firmware payload unchanged.
- **Run speeds**: the UI "motion speed" is a `movej` multiplier; "trajectory replay speed" is a time-scale for aging / joint-range playback (0.00–20.00×, 1.00 = original timeline, **0.00 = automatic hardware maximum from the firmware's per-joint `vel_max`**). At runtime it is capped by `vel_max` (the aging trajectory is limited to roughly 4.49× by default). Both are written into the per-run `hardware.yaml`; an item's explicit `criteria.speed` still overrides the replay speed.
- **Manual zero gravity**: the toolbar **进入零重力 / 退出零重力** toggle enters the gravity-compensated drag mode for hand teaching. It enables the arm first if needed, refuses to enter when the firmware installation direction differs from `arm.gravity`, and keeps the arm holding at the current pose after exit. All other arm actions are disabled while the session is active; the e-stop remains available.
- **Run history**: filter the local ledger by date, item, script fragment and result; jump to the run directory.
- **Upload**: written locally first; `var/outbox/pending/` is retried every 30 s, deleted on success, 4xx goes to `failed/`, network errors wait for the next pass.
- **Deployment check**: `--check` validates item manifests, SDK origins and writable directories.

This bench tests the arm only. The hardware layer uses `litearm-python`,
vendored under `sdk/`.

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

## Standalone binary

Download `nexform-bench-<version>-linux-amd64` from the GitHub Release, make it
executable and run it. It bundles Python, Qt, the SDKs and the item scripts, so **no Python
installation is required**.

```bash
chmod +x nexform-bench-0.1.0-linux-amd64
./nexform-bench-0.1.0-linux-amd64 --fake    # offline run
```

Logs and `var/` are written next to the executable (falling back to
`~/.local/share/nexform-bench` if that directory is read-only). Linux x86_64
with glibc, X11 and the usual udev/CAN permissions is still required.

## Release

Merging Conventional Commits to `main` triggers semantic-release (tag + GitHub
Release). A `package` job builds the sdist and wheel, and a `binary` job builds a
**self-contained Linux executable** (Python, Qt, SDK and items bundled). Each binary build pulls the latest `litearm-python`
from GitHub. PRs build the package and the binary too, so broken packaging is
caught before a tag exists. This is an internal product and is
**not published to PyPI**. See [Release and packaging](docs/release.md).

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

Hardware parameters live in `config/hardware.yaml`; criterion overrides in `config/criteria.yaml`; items this station does not support are disabled by `disabled_items` (glob) in `config/bench.yaml`, while `items_allow` marks everything else as not enabled. Both still show in the list, grouped by script directory.

The `litearm-python` SDK is vendored under `sdk/`; `sdk_paths` points there, so
a source checkout and the standalone binary run the same code. The shared
layer asserts that the imported `__file__` is under one of those directories,
and each item's run log records the SDK origin. `NEXFORM_BENCH_SDK_PATHS` can
override for local SDK development.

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

- **Real-hardware verification (2026-11-30)**: the seven arm items pass on the real arm (`Litearm1.12.3-7J`).
- **Direction check (manual confirmation)**: covered with the fake SDK; the human-confirmation flow has not been run on hardware yet.
- **Standalone binary**: built and smoke-tested (`--check`, frozen listing/child) in CI, but not yet exercised against a real arm.
- **Criterion calibration**: `arm.repeat` `max_range_mm` keeps the production
  default of 0.5 mm until measured on the real machine.
- **Repeatability**: the zero-G drag + `movej_sync` round-trip flow passes the
  fake-SDK suite; not yet validated on the real arm.
- **Upload granularity**: one record per run; per-item records require registering a `testItem` on the server first.

## Documentation

- [Documentation index](docs/index.md)
- [Architecture](docs/architecture.md)
- [Authoring test items](docs/item-authoring.md)
- [Setup](docs/setup.md)

## License

Internal NexForm repository; not for public distribution.
