# Bundled hardware SDKs

The standalone binary must run without a Python environment, so the SDK sources
used by the bench are vendored here and copied into the artifact by
`packaging/nexform-bench.spec`.

| Directory | Origin | Commit |
| --- | --- | --- |
| `litearm-python/` | `nexform-tech/litearm-python` | `a79e3d1` |
| `litegrip-python/` | `nexform-tech/litegrip-python` | `b1d2cfe` |
| `linkerbot-python-sdk/` | local LinkerHand SDK source | n/a |

The package sources and their small data files (calibration JSON, hand URDF)
are vendored. `litearm/assets/` (URDF/meshes, ~61 MB) is excluded because the
bench does not load it; `__pycache__` and `.git` are excluded. Each SDK keeps
its own `LICENSE`.

`config/hardware.yaml` pins `sdk_paths` to these directories, so a source
checkout and the frozen binary use the same code.
