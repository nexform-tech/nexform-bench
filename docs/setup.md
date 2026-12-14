English | [简体中文](setup.zh-CN.md)

This guide explains how to install, verify and run NexForm Bench.

# Setup

## Prerequisites

- Python 3.10 or newer (CI uses 3.12).
- Git.
- A desktop session to run the PyQt5 host; tests and test items are headless.
- For real hardware: the three SDKs are vendored under `sdk/`; no separate
  install is needed.
- Optional: `numpy` for the IMU direction check (`.[imu]`).

## 1. Install dependencies

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -e ".[test]"
# optional: WT9011DCL IMU direction check
pip install -e ".[imu]"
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
- `config/hardware.yaml`: SDK paths, serial port, poses, motion amplitudes, IMU, the dynamics-identification tool, the run lifecycle (activation / license-erase) scripts, and the end-effector mass/COM.
- `config/criteria.yaml`: field criterion overrides.

`litearm-python` and `litearm-tool-trajectory` are vendored under `sdk/`;
`sdk_paths` points there and `--check` asserts the imported copies. Set
`NEXFORM_BENCH_SDK_PATHS` to develop against a local SDK checkout.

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
   `arm.identify` can run before these two (configure `identify.tool`; it drives
   the arm, writes the identified parameters into firmware RAM, and persists
   them to flash with `save_params()`).
4. `arm.estop`: hand on the physical e-stop; start on J1.
5. `arm.repeat`: set up a dial indicator (rigidly mounted, probe aligned with
   the end effector). The item uses `litearm-tool-trajectory` for zero-G
   recording and `joint_follow` playback, then judges the range of N readings
   (default 5, limit 0.5 mm). The firmware must implement `joint_follow(0x08)`;
   old firmware returns `ERR{0x08,0x00}`.
6. `arm.finalizer`: home and keep enabled.

Select one item at a time and confirm the area before starting.

## Troubleshooting

### PyQt5 fails to install

Use Python 3.12 and a clean virtual environment; PyQt5 5.15.11 ships wheels for supported CPython versions.

### The wrong SDK is imported

`--check` shows the actual path and fails when it is outside `sdk_paths`. Point
`NEXFORM_BENCH_SDK_PATHS` at the intended source for the session, or update
`config/hardware.yaml`.

### "Cannot connect to server" at startup

Check `server.base_url` in `config/bench.yaml`, or use `--mock` / `--fake` to run against the local mock server.
