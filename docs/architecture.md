English | [简体中文](architecture.zh-CN.md)

This document describes the architecture of NexForm Bench for factory operators and integrators.

# Architecture

## Context

NexForm Bench is the factory outgoing test bench for NexForm products. It signs an operator in, lets them select and order test items, runs them, records every run in a local ledger and log store, and uploads results to `litearm-production-server`. It does not own the hardware protocols or the test logic; each test item owns those.

The bench must keep working when the server is offline, and the team must be able to add or replace a test item without editing the host.

## Components

| Component | Responsibility | Depends on |
| --- | --- | --- |
| PyQt5 host `app/` | Login, item selection and ordering, progress, logs, run history, upload queue, e-stop | PyQt5 |
| Runner subprocess `runner/child.py` | Discover manifests, execute in order, per-item timeout, collect events, safety callbacks | Python subprocess |
| Item contract `runner/manifest.py` | One `.py` with an `ITEM` dict and `run(ctx)` | None |
| Test items `items/**` | All test logic and hardware access | litearm / litegrip / LinkerHand SDK |
| Hardware sessions `items/_common/bench_hw.py` | Pin SDKs, open/close sessions, register safety callbacks, sample `arm_state` during runs | The three SDKs |
| Production tools `production/` | Activation, license erase (DFU), firmware flash (pyocd), parameter identification; CLI plus `service.*` items (not enabled by default) | litearm, pyusb, pyocd, external toolchain |
| Fault page `app/fault_page.py` | Per-axis fault reason/action, event history, clear/reset/read snapshot | PyQt5, `maintenance.py` |
| Ledger and logs `ledger/store.py` | `run.json` / `events.jsonl` / per-item logs / `index.jsonl` | Local disk |
| Server client `server/` | Login, test sessions, multipart upload, outbox retry, GET reconciliation | `litearm-production-server` API |
| Local mock server `mock_auth_server.py` | Offline `/api/v1` for development | Standard library |

## Data flow

1. The operator signs in; the host discovers items in a **separate subprocess** (the host never imports item code).
2. The operator selects and orders items inside the current directory tab (one tab per script directory), then starts the run; only that tab's checked items run.
3. The host creates a test session and starts one runner subprocess.
4. The subprocess executes items in order; each event goes to `events.jsonl`, the per-item log, and the stdout protocol stream.
   An arm session also emits periodic `arm_state` events (mode / enabled / fault bitmap / reasons) that drive the **Fault** tab; the host never touches the CDC during a run, only via an idle read snapshot.
5. Operator questions arrive as `ask` events; the host answers with `answer` messages.
6. When the run ends, the host writes `run.json`, appends `index.jsonl`, and enqueues the gzipped `events.jsonl`.
7. The upload thread sends asynchronously; failures stay in the outbox and retry with backoff.

Two IDs are deliberately separate: `run_id` (timestamp + hex) names the local
log directory, while `client_log_id` is a UUID used as the server
`clientLogId`, the outbox file name and the `Idempotency-Key`. The server
requires a UUID, so they must never be conflated. Outbox entries written by
older versions with a non-UUID ID are migrated on startup.

Production operations (activation, license erase, flashing, identification) are
available as CLI commands under `production/` and as `service.*` items. When run
as items they follow this flow (run record, logs, upload); the CLI path holds
the device once and writes no run record.

## Process and safety

- **One subprocess per run**: an item crash cannot take down the host or the records already written; an item exception fails only that item.
- **Timeout / stop / e-stop**: safety callbacks registered by the item are invoked immediately on the control thread, then the run is aborted.
- **Safety callbacks may run more than once** and must be idempotent; a callback registered after a stop receives the stop reason immediately.
- **Do not disable the arm at item end**: disabling can drift out of soft limits or drop the arm; the finalizer owns homing and holding.
- **The e-stop test runs on J1** (gravity-neutral) to avoid a free fall.
- **One environment check per run**: starting a run asks once for a clear area,
  a fixed arm and a reachable e-stop; test items only confirm irreversible
  actions themselves.

## Item contract

- Top-level `ITEM`: `id` / `title` / optional `domain` / `order` / `requires` / `timeout_s` / `test_item` / `criteria` / `description`.
- `run(ctx)`: returns an `ItemResult` (`ctx.pass_` / `ctx.fail` / `ctx.skip`) or raises.
- `ctx` provides logging, progress, operator questions, interruptible sleep, criteria, cross-item artifacts and safety callbacks.
- **Forbidden**: touching hardware at import time, importing PyQt5, disabling the arm at item end.

See [Authoring test items](item-authoring.md).

## Logs and ledger

```text
logs/<date>/<run-id>/
  run.json       run record (atomic write)
  events.jsonl   structured events (ts / item / script)
  console.log    item stdout/stderr
  items/NN_<item>.log
logs/index.jsonl global index (date / run / operator / items / scripts / result)
```

Every entry carries the absolute script path, so a run can be located by date, run id and script.

## Boundaries

- This repository owns the host, runner, ledger/log stores, login client and upload.
- Test logic and hardware SDKs belong to items; the host depends only on the contract.
- `litearm-production-server` owns the server-side API and long-term storage.
- The old `litearm-production-host` is a behavior reference, not a dependency.

## Decisions

- Clean rewrite: no code copied from the old host; only behavior and acceptance are reused.
- One file per item: adding or replacing an item never edits the host.
- Local-first: an outage loses nothing; upload is asynchronous and retryable.
- Pin SDK paths and assert `__file__`: this machine has stale same-name copies, and a bare `import` resolves to the wrong one.
- PyQt5 desktop host: matches the operator workflow and offline deployment.
