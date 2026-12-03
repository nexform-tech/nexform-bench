English | [简体中文](release.zh-CN.md)

This guide explains how a commit becomes a tagged release with packaged
artifacts.

# Release and packaging

## What runs when

| Trigger | Workflow | What it does |
| --- | --- | --- |
| Pull request / push | `CI` | Runs `pytest`, builds sdist + wheel, installs the wheel, and builds + smokes the frozen binary |
| Push to `main` / `master` | `Release` | semantic-release computes the version, creates the tag and GitHub Release; `package` builds sdist/wheel and `binary` builds the standalone executable |

Local commits do not publish anything. The release starts when the commit
reaches the default branch.

## Versioning

The central `nexform-tech/workflows` release job owns versioning. It reads
Conventional Commit prefixes and `.releaserc.json`:

- `feat:` -> minor
- `fix:` / `perf:` -> patch
- `chore:` / `docs:` / `test:` -> no release on their own

The tag is the source of truth. The `package` job rewrites `version` in
`pyproject.toml` and `__version__` in `src/nexform_bench/__init__.py` **in the
workspace only**; semantic-release never commits the version back. If a `sed`
matches nothing, the job fails instead of building the old version.

## Artifacts

The GitHub Release gets three sets of files:

- `nexform_bench-<version>.tar.gz` — source distribution. It carries `config/`,
  `items/`, `assets/`, `server/`, `sdk/`, `vendor/`, `docs/`.
- `nexform_bench-<version>-py3-none-any.whl` — the Python package and console
  scripts.
- `nexform-bench-<version>-linux-amd64` + `SHA256SUMS-linux-amd64` — one-file
  standalone executable. It bundles Python, PyQt5, PyYAML, python-can,
  pyserial, numpy, pyusb, pyocd, the three hardware SDKs, the item scripts,
  configs, trajectories and the `10_identify` executable. A target machine
  needs no Python environment; only the base Linux system libraries remain.
  Logs and `var/` go next to the executable, falling back to
  `~/.local/share/nexform-bench` when that directory is read-only.

Every binary build fetches the latest default branch of `litearm-python` and
`litegrip-python` from GitHub before PyInstaller. The resolved commit SHAs are
embedded as `sdk/sdk_versions.json` and printed in the build log. The dexterous
hand SDK (`linkerbot-python-sdk`) stays pinned to the vendored snapshot.
Offline builds can set `NEXFORM_BENCH_SKIP_SDK_FETCH=1` to use the source-tree
snapshots; `python packaging/fetch_sdks.py --update-vendor` refreshes those.

## PyPI

This repository is an internal product and **does not publish to PyPI**. A
public package would expose internal bench logic and requires an explicit
trusted-publisher setup. If that changes, add a `publish` job mirroring
`litearm-python` (OIDC trusted publishing, no API token).

## Reproducing locally

```bash
python -m pip install --upgrade build
python -m build
python -m pip install --force-reinstall --no-deps dist/*.whl
python -c "import nexform_bench; print(nexform_bench.__version__)"

# standalone binary (needs a clean venv: no obsolete `pathlib` backport)
pip install -e ".[test,imu,production]" pyinstaller pyocd
python packaging/build.py --version 0.1.0
```

## Failure modes

- A broken `pyproject.toml` or `MANIFEST.in` fails the PR's `Build the package`
  step, before a tag is created.
- A release with no `new_tag` skips the `package` job; nothing is published.
- Missing GitHub Actions `contents: write` permission makes the artifact upload
  fail after the tag exists; fix permissions and re-run the job.
