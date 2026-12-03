English | [简体中文](setup.zh-CN.md)

This guide explains how to install, verify and run NexForm Bench.

# Setup

## Prerequisites

- Python 3.10 or newer (CI uses 3.12).
- Git.
- A desktop session to run the PyQt5 host; tests and test items are headless.
- For real hardware: the three SDKs are vendored under `sdk/`; no separate
  install is needed.
- Optional: `numpy` for the IMU direction check (`.[imu]`), `pyusb` +
  `libusb-package` for license erase (`.[production]`), and `pyocd` for
  firmware flashing.

## 1. Install dependencies

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -e ".[test]"
# optional feature sets
pip install -e ".[imu]"          # WT9011DCL IMU direction check
pip install -e ".[production]"   # pyusb for DFU license erase
```

## 2. Verify

```bash
pytest
PYTHONPATH=src python -m nexform_bench --check
```

`--check` reports:

- discovered items and manifest errors;
- the actual SDK import paths (they must be under `sdk_paths` in `config/hardware.yaml`);
- whether the log and outbox directories are writable.

Expected: all tests pass and `--check` exits 0.

## 3. Configuration

- `config/bench.yaml`: title, station, model, server, upload retry, local mock.
- `config/hardware.yaml`: SDK paths, serial port, CAN, gripper calibration, poses, motion amplitudes, IMU.
- `config/criteria.yaml`: field criterion overrides.
- `config/production.yaml` (optional): flash/identify tool defaults. Copy from
  `config/production.yaml.example`; the real file is gitignored. Activation
  settings live in `items/service/010_activate.py`.

The three SDKs are vendored under `sdk/`; `sdk_paths` points there and `--check`
asserts the imported copies. Set `NEXFORM_BENCH_SDK_PATHS` to develop against
local SDK checkouts.

## 4. Run

```bash
nexform-bench                  # normal start
nexform-bench --mock           # local mock auth + real hardware
nexform-bench --fake           # no hardware + local mock auth
```

`--fake` mock accounts: `tester / litearm123`, or administrator `admin / admin123`.

Without installing:

```bash
PYTHONPATH=src python -m nexform_bench --fake
```

## 5. Real-hardware bring-up order

1. `arm.pretest`: read-only; firmware, license, joint parameters.
2. `arm.home`: homing.
3. `arm.direction`, `arm.zero_g`: small moves and drift. For the IMU criterion,
   set `imu.enabled: true` and check `imu.cal_file` before starting.
4. `arm.estop`: hand on the physical e-stop; start on J1.
5. `arm.repeat`: fill `test_a` / `test_b` poses first.
6. `arm.finalizer`: home and keep enabled.

Select one item at a time. `arm.motor_zero` is a destructive production step
(firmware ≥ 1.14.2, motor flash write); run it on its own with an operator
holding the axis. Production service commands are documented in
[Production tools](production-tools.md).

## Troubleshooting

### PyQt5 fails to install

Use Python 3.12 and a clean virtual environment; PyQt5 5.15.11 ships wheels for supported CPython versions.

### The wrong SDK is imported

`--check` shows the actual path and fails when it is outside `sdk_paths`. Point
`NEXFORM_BENCH_SDK_PATHS` at the intended source for the session, or update
`config/hardware.yaml`.

### "Cannot connect to server" at startup

Check `server.base_url` in `config/bench.yaml`, or use `--mock` / `--fake` to run against the local mock server.
