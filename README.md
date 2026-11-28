English | [简体中文](README.zh-CN.md)

NexForm Bench is the factory outgoing test bench for NexForm products. Operators sign in, run test items against motors, arms and end effectors, keep a local ledger and per-run logs, and upload results to the production server. Every test item is a standalone Python program, so the bench can add, replace or reorder tests without rebuilding the host.

# NexForm Bench

This repository is a clean rewrite of [`litearm-production-host`](https://github.com/nexform-tech/litearm-production-host). The old repository is a behavior reference only; no code is copied.

## Features

- Login and operator identity.
- Ledger (台账): one record per run, with operator, station, device serial, item, verdict and timestamps.
- Test runs: selectable and ordered test items, with pass / fail / abort outcomes.
- Logs: per-run stdout/stderr plus structured JSONL events; local retention.
- Pluggable test items: each item is a Python program with a small manifest; the runner discovers, executes and collects its result.
- Upload: asynchronous ledger/log upload to `litearm-production-server`; local-first, so a network outage does not lose records.

## Install

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -e ".[test]"
```

## Usage

The PyQt5 host and the test-item runner are being built. The initial scaffold ships the Python package, the smoke test and the repository standards.

```bash
pytest
```

## Documentation

- [Documentation index](docs/index.md)
- [Architecture](docs/architecture.md)
- [Setup](docs/setup.md)

## License

Internal NexForm repository; not for public distribution.
