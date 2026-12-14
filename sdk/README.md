# Bundled hardware SDKs

The standalone binary must run without a Python environment, so the SDK sources
used by the bench are vendored here and copied into the artifact by
`packaging/nexform-bench.spec`.

The bench tests the arm only. Two sources are bundled:

| Directory | Origin | Commit |
| --- | --- | --- |
| `litearm-python/` | `nexform-tech/litearm-python` | refreshed by `packaging/fetch_sdks.py` |
| `litearm-tool-trajectory/` | `nexform-tech/litearm-tool-trajectory` | refreshed by `packaging/fetch_sdks.py` |

`litearm-tool-trajectory` owns zero-gravity trajectory recording and
`joint_follow` playback; test items call its Python API instead of
reimplementing sampling or streaming. It requires `litearm-python` v2.5+
(`Arm.joint_follow`) and firmware support for `CMD_JOINT_FOLLOW (0x08)`.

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
