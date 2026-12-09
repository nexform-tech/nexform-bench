# Bundled hardware SDKs

The standalone binary must run without a Python environment, so the SDK sources
used by the bench are vendored here and copied into the artifact by
`packaging/nexform-bench.spec`.

The bench tests the arm only, so there is exactly one bundled SDK:

| Directory | Origin | Commit |
| --- | --- | --- |
| `litearm-python/` | `nexform-tech/litearm-python` | refreshed by `packaging/fetch_sdks.py` |

Binary builds **always fetch the latest default branch** of `litearm-python`
from GitHub before PyInstaller (`packaging/build.py`); the commit SHA is written
to `sdk/sdk_versions.json` inside the artifact.

Refresh the source-tree snapshot with:

```bash
python packaging/fetch_sdks.py --update-vendor
```

The package sources and their small data files are vendored. `litearm/assets/`
(URDF/meshes, ~61 MB) is excluded because the bench does not load it;
`__pycache__` and `.git` are excluded. The SDK keeps its own `LICENSE`.

`config/hardware.yaml` pins `sdk_paths` to this directory, so a source checkout
and the frozen binary use the same code.
