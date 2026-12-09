# Activation / license-erase scripts

These two CLIs are the production start/stop hooks. They came from the old
production host and are invoked by `nexform_bench.lifecycle` around every real
run (not in `--fake` / `--dry-run`):

| Script | When | What it does | Needs |
| --- | --- | --- | --- |
| `activate.py` | before the first item | reads `0x2F`, obtains a credential (cloud service or local `lic.json`), writes it with `0x3F`, reads it back | the arm on USB CDC |
| `erase_license.py` | after the last item (also on stop/e-stop) | `0x15` into DFU, erases sector 6 (`0x080C0000`), resets, reconnects and checks `0x2F state == 0` | the arm + DFU access (`0483:df11`) |

Both delegate the real work to a checkout of `litearm-production-host`:

```text
litearm-production-host/
  litearm_hw/hw/activation.py          # credential parsing + activation service
  litearm_hw/hw/production_config.py   # production.yaml
  litearm_production_host/fullarm/erase.py
```

Configure the checkout with `lifecycle.activation.host` /
`lifecycle.erase.host` in `config/hardware.yaml`, or point `--host` manually.
Pass `--help` to either script for the standalone options.

## Cloud vs local credential

`activate.py` defaults to the activation service in the production host's
`production.yaml` (`https://act.nexform.tech`) and submits that file's contact
block. To stay offline, set `lifecycle.activation.license_file` to a local
`lic.json`; the script then never opens a network connection.

## Why erase runs after stop too

The outbound machine must not stay unlocked. The post hook runs even when the
operator stops the run or an item aborts, as long as activation succeeded. It
disables the arm first (the DFU path requires it), so a loaded arm can sag —
keep the arm supported at the end of the run.

## Files in this directory

- `activate.py` — copied from `/home/llx/1111/激活.py`
- `erase_license.py` — copied from `/home/llx/1111/擦除激活.py`

The ASCII file names are intentional; the bench's program files must not use
non-ASCII names.
