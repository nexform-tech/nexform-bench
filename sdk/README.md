# Bundled hardware SDKs

The standalone binary must run without a Python environment, so the SDK sources
used by the bench are vendored here and copied into the artifact by
`packaging/nexform-bench.spec`.

| Directory | Origin | Commit |
| --- | --- | --- |
| `litearm-python/` | `nexform-tech/litearm-python` | refreshed by `packaging/fetch_sdks.py` |
| `litegrip-python/` | `nexform-tech/litegrip-python` | refreshed by `packaging/fetch_sdks.py` |
| `linkerbot-python-sdk/` | local LinkerHand SDK source | pinned |

Binary builds **always fetch the latest default branch** of `litearm-python` and
`litegrip-python` from GitHub before PyInstaller (`packaging/build.py`); the
commit SHAs are written to `sdk/sdk_versions.json` inside the artifact. The
dexterous-hand SDK stays pinned to this vendored copy for now.

Refresh the source-tree snapshots with:

```bash
python packaging/fetch_sdks.py --update-vendor
```

The package sources and their small data files (calibration JSON, hand URDF)
are vendored. `litearm/assets/` (URDF/meshes, ~61 MB) is excluded because the
bench does not load it; `__pycache__` and `.git` are excluded. Each SDK keeps
its own `LICENSE`.

`config/hardware.yaml` pins `sdk_paths` to these directories, so a source
checkout and the frozen binary use the same code.
