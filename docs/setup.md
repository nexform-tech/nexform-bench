English | [简体中文](setup.zh-CN.md)

This guide installs and verifies the NexForm Bench scaffold for developers.

# Setup

## Prerequisites

- Python 3.12 for CI parity; Python 3.10+ is supported by the package.
- Git.
- A desktop session only when running the PyQt5 host; the scaffold tests are headless.

## 1. Install dependencies

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -e ".[test]"
```

## 2. Verify

```bash
pytest
ruff check .
```

Expected result: the smoke test passes and `ruff` reports no issues.

## 3. Run the host

The PyQt5 host and the test-item runner are not implemented yet. This section
will gain the real entry point as the rewrite lands.

## Troubleshooting

**PyQt5 fails to install**

Use Python 3.12 in a clean virtual environment. PyQt5 5.15.11 ships wheels for
supported CPython versions; a source build needs Qt development headers and is
not required for this scaffold.
