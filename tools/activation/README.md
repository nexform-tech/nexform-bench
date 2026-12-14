# Activation / license-erase CLIs

These two manual CLIs expose the same code that `nexform_bench.lifecycle` runs
in-process around every real run (not in `--fake` / `--dry-run`):

| Script | When | What it does | Needs |
| --- | --- | --- | --- |
| `activate.py` | before the first item | reads `0x2F`, obtains a credential (cloud service or local `lic.json`), writes it with `0x3F`, reads it back | the arm on USB CDC |
| `erase_license.py` | after the last item (also on stop/e-stop) | `0x15` into DFU, erases sector 6 (`0x080C0000`), resets, reconnects and checks `0x2F state == 0` | the arm + DFU access (`0483:df11`) |

The real work lives in the package and is bundled with the release:

| Module | Responsibility |
| --- | --- |
| `nexform_bench/activation.py` | credential parsing, activation service client, device-side `0x3F` flow |
| `nexform_bench/production_config.py` | `config/production.yaml` parsing and validation |
| `nexform_bench/erase.py` | DFU access preflight and the `0x15` → erase → reset → verify flow |
| `nexform_bench/dfu_engine.py` | vendored DfuSe engine (pyusb + libusb) |

No `litearm-production-host` checkout and no system Python are required: the
hooks call these modules directly, and the frozen binary ships pyusb and
`libusb-package`. On Linux the operator needs a one-time udev rule for
`0483:df11`; the erase error prints the exact commands.

## Cloud vs local credential

Activation defaults to the service in `config/production.yaml`
(`https://act.nexform.tech`) and submits that file's contact block. Copy
`config/production.yaml.example` to `config/production.yaml` and fill the
`REPLACE_ME` placeholders (for a frozen build, put it next to the executable).
To stay offline, set `lifecycle.activation.license_file` to a local `lic.json`;
activation then never opens a network connection.

## Why erase runs after stop too

The outbound machine must not stay unlocked. The post hook runs even when the
operator stops the run or an item aborts, as long as activation succeeded. It
disables the arm first (the DFU path requires it), so a loaded arm can sag —
keep the arm supported at the end of the run.

The ASCII file names are intentional; program files must not use non-ASCII
names.
