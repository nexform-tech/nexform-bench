English | [简体中文](release.zh-CN.md)

This guide explains how a commit becomes a tagged release with packaged
artifacts.

# Release and packaging

## What runs when

| Trigger | Workflow | What it does |
| --- | --- | --- |
| Pull request / push | `CI` | Runs `pytest`, builds sdist + wheel, installs the wheel and imports the package |
| Push to `main` / `master` | `Release` | semantic-release computes the version, creates the tag and GitHub Release; the `package` job builds and attaches the artifacts |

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

The GitHub Release gets two files:

- `nexform_bench-<version>.tar.gz` — source distribution. It carries `config/`,
  `items/`, `assets/`, `server/`, `docs/`, so the tagged tree is a runnable
  bench.
- `nexform_bench-<version>-py3-none-any.whl` — the Python package and console
  scripts.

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
```

## Failure modes

- A broken `pyproject.toml` or `MANIFEST.in` fails the PR's `Build the package`
  step, before a tag is created.
- A release with no `new_tag` skips the `package` job; nothing is published.
- Missing GitHub Actions `contents: write` permission makes the artifact upload
  fail after the tag exists; fix permissions and re-run the job.
