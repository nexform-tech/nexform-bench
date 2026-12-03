English | [简体中文](production-tools.zh-CN.md)

This guide explains the production operations: activation, license erase,
firmware flashing and parameter identification.

# Production tools

These operations are test items under `items/service/`, shown in the host's
`service` tab. They are not enabled by default (`items_allow` is `arm.*`), so
the operator must tick them manually. Each run is recorded and uploaded like
any other item.

There is no separate command-line entry: the implementation lives in
`items/_common/production/`, and the items in `items/service/` are its entry
points.

| Item | Purpose |
| --- | --- |
| `service.activate` | Write the activation record (`0x3F`) |
| `service.erase_license` | Erase license sector 6 through DFU |
| `service.flash` | Flash firmware with pyocd / DAPLink (SWD) |
| `service.identify` | Run the parameter identification |

## Configuration

- `service.activate` is configuration-free: the activation URL and contact are
  constants at the top of `items/service/010_activate.py` (edit them when the
  line changes). The `license` and `url` criteria still override the credential
  source and the service address.
- `service.flash` and `service.identify` accept their settings as criteria; if
  `config/production.yaml` exists, its `flash` / `identify` sections provide
  defaults. Copy `config/production.yaml.example` to use that file; the real
  file is gitignored.

Criteria are defaults in each item's `ITEM["criteria"]` and can be overridden
in `config/criteria.yaml` or with `--set` on a standalone run.

## service.activate

Writes the license record with `CMD_ACTIVATE 0x3F`.

- Credential source: cloud (default; submits the item's embedded contact), or
  a local file with the `license` criterion pointing at `lic.json`.
- Reads `0x2F` first; an already activated device is left alone unless
  `force` is true.
- Refuses to write while the arm is enabled. `disable` disables it first;
  support the arm, because a loaded joint will drop.
- Reads `0x2F` back after writing and fails if the device is still not
  activated.

## service.erase_license

Erases only license sector 6 (`0x080C0000`) through the ROM bootloader.

- The item defaults to `disable: true`: `arm.finalizer` leaves the arm enabled,
  so the item asks for support confirmation, disables the arm, verifies
  `enabled == false`, and only then enters DFU. Set the `disable` criterion to
  `false` to require a manually disabled arm instead.
- Checks DFU access **before** entering DFU. If the user cannot open
  `0483:df11`, entering DFU would leave the board in the bootloader. On Linux
  it can install a udev rule; `repair: false` disables that.
- Erase success requires the device to stay busy longer than 0.15 s; a fake
  erase returns in ~11 ms and is rejected.
- After `leave(reset)`, it polls until the CDC reappears, then checks that the
  read-back UID matches the original and `state == 0`.

## service.flash

Flashes through a DAPLink/CMSIS-DAP probe with `pyocd` (SWD). It does not use
DFU.

- Skips itself when the `firmware` criterion is empty.
- Accepts `.bin` (needs `addr`), `.hex` and `.elf`.
- Refuses while the arm is enabled: SWD halt stops TIM3 and the motors lose
  torque in about 100 ms. `disable` disables after confirmation.
- Defaults target `stm32h723xx`, 400 kHz, `attach` (H723 `halt` /
  `under-reset` fail on the DBGMCU ID read).
- After flashing it waits for the CDC to reappear and reads the firmware
  version. A missing CDC is reported as a warning, not a flash failure.

## service.identify

Runs the parameter identification.

- Uses the `litearm-python` SDK for the firmware handshake, reset and enable;
  only `10_identify` is needed as an external executable. It is bundled under
  `vendor/identify/` and can be overridden with the `bin_dir` criterion.
- Requires a 7J arm (`firmware: LitearmX.Y.Z-7J | n = 7`).
- Resets and enables the arm, then runs the Fourier excitation; reset may
  briefly lose holding torque, so support the arm and keep the area clear.
- Validates the SN template (seven `dynamics_parameters` blocks with the 16
  required keys) and exports the newest `SN_*.yaml` under the run directory
  (or the `output` criterion).

## Related items

Two arm tests are items under `items/arm/`:

- `arm.direction` (`items/arm/040_direction.py`): encoder criteria plus
  optional WT9011DCL IMU axis check. Configure `imu.enabled`, `imu.port` and
  `imu.cal_file` in `config/hardware.yaml`. Re-calibrate the install rotation
  with `python items/arm/040_direction.py --yes --set imu_calibrate=true`.
- `arm.motor_zero` (`items/arm/090_motor_zero.py`): firmware ≥ 1.14.2; each
  axis is widened, driven into both hard stops, moved to q_zero, then written
  with `0x0C` after an operator confirms the axis is supported. The write is
  irreversible, so the item is disabled by default in `config/bench.yaml`
  (`disabled_items`): it is not checked by default, and must be ticked
  manually for a dedicated zeroing run. The item restores the original soft
  limits and re-enables the arm at the end.

## Dependencies

| Feature | Extra | Notes |
| --- | --- | --- |
| IMU direction check | `pip install -e ".[imu]"` | numpy |
| License erase | `pip install -e ".[production]"` | pyusb + libusb-package |
| Firmware flash | install `pyocd` separately | external tool |
| Identification | bundled `vendor/identify/10_identify` | no C++ build needed |
