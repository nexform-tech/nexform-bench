English | [简体中文](architecture.zh-CN.md)

This document describes the architecture of NexForm Bench for factory operators and integrators.

# Architecture

## Context

NexForm Bench is the factory outgoing test bench for NexForm products. It signs an operator in, runs test items against a device, records every run in a local ledger and log store, and uploads results to `litearm-production-server`. It does not own the hardware protocols or the test logic; each test item owns those.

The bench must keep working when the server is offline, and the team must be able to add or replace a test item without editing the host.

## Components

| Component | Responsibility | Depends on |
|---|---|---|
| PyQt5 host | Login, station/device selection, test flow, ledger and log views, operator feedback | Python, PyQt5 |
| Test item runner | Discover items, validate manifests, execute each item, enforce timeouts, capture stdout/stderr, parse the result | Python subprocess |
| Test item contract | One Python program plus a small manifest per item; stable CLI and JSON result | The item's own dependencies |
| Ledger store | Append-only run records: operator, station, device, item, verdict, timestamps, sync state | Local SQLite |
| Log store | Per-run stdout/stderr and structured JSONL events; local retention | Local disk |
| Server client | Upload ledger rows and logs, retry with backoff, keep unsent rows queued | `litearm-production-server` API |
| Auth | Operator identity; the exact backend (local accounts or server-issued credentials) is an open decision | TBD |

## Data flow

1. Operator signs in and selects the station and device.
2. The host builds a run from the selected test items.
3. The runner executes each item as `python <item>.py ...` in a fixed working directory, with a timeout.
4. The item prints a JSON result and exits non-zero on failure; its stdout/stderr goes to the run log.
5. The host appends a ledger row and the run log, then shows the verdict.
6. The server client uploads pending rows/logs asynchronously; failures stay queued.

## Boundaries

- This repository owns the host, runner, ledger/log stores, auth client and server upload.
- Test item logic and hardware/protocol SDKs may live beside the host or in separate packages; the bench only depends on the item contract.
- `litearm-production-server` owns the server-side API and long-term storage.
- The old `litearm-production-host` is a behavior reference, not a dependency.

## Decisions

- Clean rewrite: no code is copied from `litearm-production-host`; only behavior and acceptance are reused.
- Pluggable Python items: one program per test, discovered by manifest; the host stays stable while tests change.
- Local-first ledger and logs: the factory floor may be offline; upload is asynchronous and retryable.
- PyQt5 desktop host: matches the existing operator workflow and offline deployment.
