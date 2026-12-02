# -*- coding: utf-8 -*-
"""STM32 ROM bootloader（USB-DFU / DfuSe）擦除引擎。

只保留「擦授权扇区」需要的那条路径：找 ``0483:df11`` → 打开 → 擦扇区 6
(``0x080C0000``) → 复位回应用。用 pyusb 直接实现，不依赖 dfu-util /
STM32CubeProgrammer。

⚠ 这里每一条时序都是真机烧砖换来的，改动前先看注释：

- DfuSe 特殊命令（SET_ADDRESS/ERASE）**都用 wBlockNum=0**，靠载荷首字节
  区分；把 ERASE 写成 1 会让设备只忙 11 ms 就回成功而扇区一字未擦。
- ``_wait`` 必须在 ``state not in (DNLOAD_SYNC, DNBUSY)`` 时才放行，并二次
  确认；提前放行会让相邻块二次编程同一批 flash word，H7 产生 ECC 坏字。
- 擦除成功用**忙时长下界**（>0.15 s）确认，不依赖 UPLOAD。
"""
from __future__ import annotations

try:
    import grp
except ImportError:                              # pragma: no cover —— Windows
    grp = None
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, Iterable, Optional, Tuple

try:
    import usb.core
    import usb.util
    _HAVE_PYUSB = True
except ImportError:                              # pragma: no cover
    _HAVE_PYUSB = False

# ── DFU 常量 ────────────────────────────────────────────────────────────────
VID, PID = 0x0483, 0xDF11
BMREQ_OUT = 0x21
BMREQ_IN = 0xA1

DFU_DETACH = 0
DFU_DNLOAD = 1
DFU_UPLOAD = 2
DFU_GETSTATUS = 3
DFU_CLRSTATUS = 4

DFU_STATE_DFU_IDLE = 2
DFU_STATE_DNLOAD_SYNC = 3
DFU_STATE_DNBUSY = 4
DFU_STATE_ERROR = 10

#: 设备「还在干活」的状态。这两个状态下上一块尚未落盘，提前放行会二次编程。
_BUSY_STATES = (DFU_STATE_DNLOAD_SYNC, DFU_STATE_DNBUSY)

FLASH_WORD = 32
DFUSE_SET_ADDRESS = 0x21
DFUSE_ERASE = 0x41

#: DfuSe 特殊命令都用 wBlockNum=0（见模块注释），数据块从 2 开始。
WBLOCK_SET_ADDRESS = 0
WBLOCK_ERASE = 0
WBLOCK_DATA0 = 2

#: 真实擦除 128 KB 扇区实测 1.865 s；假擦除只忙 ~11 ms。低于 0.15 s 判没擦。
ERASE_MIN_BUSY_S = 0.15

FLASH_BASE = 0x08000000
SECTOR_SIZE = 0x20000
LICENSE_SECTOR_START = 0x080C0000
LICENSE_SECTOR_END = 0x080E0000

DETACH_TIMEOUT_MS = 255
DFU_APPEAR_TIMEOUT_S = 20.0

#: udev 规则：能打开 0483:df11 才允许进 DFU（否则板子会卡在 bootloader）。
UDEV_RULE_DIRS = (
    "/etc/udev/rules.d",
    "/run/udev/rules.d",
    "/usr/lib/udev/rules.d",
    "/lib/udev/rules.d",
)
DFU_ACCESS_ENV = "NEXFORM_BENCH_DFU_ACCESS"
_DFU_RULE_PATH = "/etc/udev/rules.d/99-litearm-dfu.rules"
_DFU_RULE_TEXT = ('SUBSYSTEM=="usb", ATTR{idVendor}=="0483", '
                  'ATTR{idProduct}=="df11", MODE="0666"\n')
_UDEV_FIX = (
    '  echo \'SUBSYSTEM=="usb", ATTR{idVendor}=="0483", '
    'ATTR{idProduct}=="df11", MODE="0666"\' \\\n'
    "    | sudo tee /etc/udev/rules.d/99-litearm-dfu.rules\n"
    "  sudo udevadm control --reload-rules && sudo udevadm trigger\n"
    "  然后给板子断电重上电（让规则作用到新插入的设备）。"
)


class DfuError(Exception):
    pass


# ── libusb 后端 ─────────────────────────────────────────────────────────────
_backend = None
_backend_label = "未解析"
_backend_resolved = False


def _load_backend():
    """找 libusb 后端。优先 libusb-package（自带 DLL），再试 pyusb 自带查找。"""
    try:
        import libusb_package
        be = libusb_package.get_libusb1_backend()
        if be is not None:
            try:
                return be, f"libusb-package: {libusb_package.get_library_path()}"
            except Exception:                    # noqa: BLE001
                return be, "libusb-package"
    except Exception:                            # noqa: BLE001
        pass
    try:
        import usb.backend.libusb1
        be = usb.backend.libusb1.get_backend()
        if be is not None:
            return be, "pyusb 自带 libusb"
    except Exception:                            # noqa: BLE001
        pass
    return None, "找不到 libusb 后端 (pip install libusb-package)"


def get_backend():
    global _backend, _backend_label, _backend_resolved
    if not _backend_resolved:
        _backend_resolved = True
        if _HAVE_PYUSB:
            _backend, _backend_label = _load_backend()
    return _backend


def backend_status() -> str:
    if not _HAVE_PYUSB:
        return "未安装 pyusb (pip install pyusb)"
    get_backend()
    return _backend_label


def available() -> bool:
    return _HAVE_PYUSB and get_backend() is not None


def find_device():
    if not _HAVE_PYUSB:
        return None
    return usb.core.find(idVendor=VID, idProduct=PID, backend=get_backend())


# ── DFU 会话 ────────────────────────────────────────────────────────────────
class DfuDevice:
    """一个已打开的 DFU 会话。用 with 或显式 close()。"""

    def __init__(self, dev=None, transfer_size: int = 1024):
        self.dev = dev or find_device()
        if self.dev is None:
            raise DfuError(
                "找不到 DFU 设备 (VID:PID = 0483:DF11) —— 芯片是否已进入 bootloader?")
        if transfer_size <= 0 or transfer_size % FLASH_WORD:
            raise DfuError(
                f"wTransferSize={transfer_size} 不是 {FLASH_WORD} B flash word 的"
                "整数倍；块边界会切在 flash word 中间，相邻块会二次编程")
        self.transfer_size = transfer_size
        self.intf = 0
        self._upload_ok: Optional[bool] = None

    def open(self) -> "DfuDevice":
        try:
            self.dev.set_configuration()
        except usb.core.USBError:
            pass
        try:
            usb.util.claim_interface(self.dev, self.intf)
        except Exception:                        # noqa: BLE001
            pass
        try:
            self.dev.set_interface_altsetting(
                interface=self.intf, alternate_setting=0)
        except usb.core.USBError as exc:
            raise DfuError(f"选择 alt=0 失败: {exc}") from exc
        return self

    def close(self) -> None:
        try:
            usb.util.dispose_resources(self.dev)
        except Exception:                        # noqa: BLE001
            pass

    def __enter__(self) -> "DfuDevice":
        return self.open()

    def __exit__(self, *_exc) -> None:
        self.close()

    def get_status(self) -> Tuple[int, int, int]:
        data = self.dev.ctrl_transfer(
            BMREQ_IN, DFU_GETSTATUS, 0, self.intf, 6, timeout=5000)
        if len(data) < 6:
            raise DfuError(f"GETSTATUS 返回 {len(data)} 字节")
        status = data[0]
        timeout = data[1] | (data[2] << 8) | (data[3] << 16)
        state = data[4]
        if status != 0:
            raise DfuError(f"设备报错 bStatus=0x{status:02X} (bState={state})")
        return status, timeout, state

    def _wait(self) -> None:
        """等到设备真正离开干活态；二次确认防止 status stage 后的延迟切换。"""
        state = None
        for _ in range(200):
            _status, timeout, state = self.get_status()
            if state not in _BUSY_STATES:
                time.sleep(max(timeout, 5) / 1000.0)
                _s2, timeout2, state2 = self.get_status()
                if state2 not in _BUSY_STATES:
                    return
                state, timeout = state2, timeout2
                continue
            time.sleep(max(timeout, 5) / 1000.0)
        raise DfuError(f"设备长时间停在干活态 (bState={state})")

    def dnload(self, block_num: int, data: bytes) -> None:
        self.dev.ctrl_transfer(
            BMREQ_OUT, DFU_DNLOAD, block_num, self.intf, data, timeout=10000)
        self._wait()

    def _raw_status(self):
        try:
            data = self.dev.ctrl_transfer(
                BMREQ_IN, DFU_GETSTATUS, 0, self.intf, 6, timeout=2000)
            if len(data) < 6:
                return None
            return data[0], data[1] | (data[2] << 8) | (data[3] << 16), data[4]
        except usb.core.USBError:
            return None

    def clr_status(self) -> None:
        """把设备清回 dfuIDLE(2)。UPLOAD/DNLOAD 相位切换必须靠它。"""
        state = self._raw_status()
        if state is not None and state[2] == DFU_STATE_DFU_IDLE and state[0] == 0:
            return
        for _ in range(4):
            try:
                self.dev.ctrl_transfer(
                    BMREQ_OUT, DFU_CLRSTATUS, 0, self.intf, None, timeout=2000)
            except usb.core.USBError:
                pass
            time.sleep(0.05)
            state = self._raw_status()
            if state is not None and state[2] != DFU_STATE_ERROR:
                return
        raise DfuError("DFU_CLRSTATUS 之后设备仍在 dfuERROR —— 无法恢复命令相位")

    def upload(self, block_num: int, length: int) -> bytes:
        return bytes(self.dev.ctrl_transfer(
            BMREQ_IN, DFU_UPLOAD, block_num, self.intf, length, timeout=10000))

    def set_address(self, addr: int) -> None:
        self.clr_status()
        self.dnload(WBLOCK_SET_ADDRESS,
                    bytes([DFUSE_SET_ADDRESS]) + addr.to_bytes(4, "little"))

    def erase_sector_at(self, addr: int) -> None:
        self.dnload(WBLOCK_ERASE, bytes([DFUSE_ERASE]) + addr.to_bytes(4, "little"))

    def read_back(self, addr: int, length: int) -> bytes:
        """读回 Flash：clr → set_address → clr → 逐块 UPLOAD。"""
        self.clr_status()
        self.set_address(addr)
        self.clr_status()
        buf = bytearray()
        block = WBLOCK_DATA0
        while len(buf) < length:
            want = min(self.transfer_size, length - len(buf))
            chunk = self.upload(block, want)
            if not chunk:
                break
            buf += chunk
            block += 1
        return bytes(buf)

    def upload_supported(self) -> bool:
        if self._upload_ok is None:
            try:
                self.read_back(FLASH_BASE, 32)
                self._upload_ok = True
            except Exception:                    # noqa: BLE001
                self._upload_ok = False
        return bool(self._upload_ok)

    def sector_is_erased(self, addr: int) -> bool:
        try:
            data = self.read_back(addr, SECTOR_SIZE)
        except Exception:                        # noqa: BLE001
            return False
        return len(data) == SECTOR_SIZE and all(b == 0xFF for b in data)

    def erase_sector_verified(self, addr: int,
                              note: Optional[Callable[[str], None]] = None) -> None:
        """擦一个扇区，并用忙时长下界（+ 可用时读回 0xFF）确认真的擦了。"""
        self.set_address(addr)
        started = time.perf_counter()
        self.erase_sector_at(addr)
        busy = time.perf_counter() - started
        if busy < ERASE_MIN_BUSY_S:
            raise DfuError(
                f"扇区 0x{addr:08X} 的擦除只让设备忙了 {busy * 1000:.0f} ms"
                f"（真实擦除需 >{ERASE_MIN_BUSY_S * 1000:.0f} ms）—— 判定为没擦，"
                "拒绝继续。ERASE 的 wBlockNum 必须为 0。")
        if not self.upload_supported():
            if note:
                note(f"擦除扇区 0x{addr:08X} 耗时 {busy:.2f} s ✓"
                     "（忙时长下界通过；本机无 UPLOAD，无法再读回复核）")
            return
        for _ in range(300):
            if self.sector_is_erased(addr):
                if note:
                    note(f"擦除扇区 0x{addr:08X} 耗时 {busy:.2f} s，"
                         "读回复核全 0xFF ✓")
                return
            time.sleep(0.1)
        raise DfuError(
            f"扇区 0x{addr:08X} 擦除后仍有非 0xFF 字节（已等 ~30 s）—— 拒绝继续")

    def leave(self, reset: bool = True) -> None:
        if reset:
            try:
                self.dev.ctrl_transfer(
                    BMREQ_OUT, DFU_DETACH, DETACH_TIMEOUT_MS, self.intf,
                    None, timeout=2000)
            except usb.core.USBError:
                pass
        self.close()


# ── DFU 权限（udev）─────────────────────────────────────────────────────────
def _logical_rules(text: str) -> Iterable[str]:
    buf = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            buf += line[:-1].rstrip() + " "
            continue
        yield buf + line
        buf = ""
    if buf:
        yield buf


def _rule_grants_access(line: str) -> bool:
    low = line.lower()
    if "uaccess" in low:
        return True
    match = re.search(r'mode\s*[:+]?=\s*"?([0-7]{3,4})', low)
    if not match:
        return False
    mode = int(match.group(1), 8)
    if mode & 0o002:
        return True
    group = re.search(r'group\s*[:+]?=\s*"([^"]+)"', line, re.I)
    if group and (mode & 0o020) and grp is not None:
        try:
            gid = grp.getgrnam(group.group(1)).gr_gid
        except KeyError:
            return False
        return gid in os.getgroups()
    return False


def preflight_dfu_access() -> str:
    """进 DFU **之前**确认能打开 0483:df11；返回空串表示可以。"""
    if os.environ.get(DFU_ACCESS_ENV, "").strip().lower() in ("1", "true", "yes", "on"):
        return ""
    if not sys.platform.startswith("linux"):
        return ""
    if os.geteuid() == 0:
        return ""
    if not available():
        return (f"DFU 后端不可用（{backend_status()}），无法在擦除后把板子拉出 "
                "bootloader，因此不进入 DFU")
    matched = []
    for directory in UDEV_RULE_DIRS:
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        for name in names:
            if not name.endswith(".rules"):
                continue
            try:
                text = Path(directory, name).read_text(
                    encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for line in _logical_rules(text):
                low = line.lower()
                if "0483" in low and "df11" in low:
                    matched.append(line)
    if any(_rule_grants_access(line) for line in matched):
        return ""
    return (
        "当前用户没有打开 STM32 DFU 设备（0483:df11）的权限。擦除必须先跳进 "
        "ROM bootloader，而缺少权限时无法把它再拉回应用模式——板子会停在 "
        "bootloader。本次因此不进入 DFU。修复后重试：\n" + _UDEV_FIX + "\n"
        f"（确认已能访问时可设 {DFU_ACCESS_ENV}=1 跳过本检查。）")


def _apply_privileged(cmds) -> Tuple[bool, str]:
    """root / sudo -n / pkexec 依次尝试执行管理员命令。"""
    def run(argv):
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, str(exc)
        if proc.returncode != 0:
            return False, (proc.stderr or proc.stdout or "").strip()
        return True, ""

    if hasattr(os, "geteuid") and os.geteuid() == 0:
        for cmd in cmds:
            ok, msg = run(["sh", "-c", cmd])
            if not ok:
                return False, msg
        return True, ""
    for prefix in (["sudo", "-n"], ["pkexec"]):
        ok_all = True
        for cmd in cmds:
            ok, msg = run([*prefix, "sh", "-c", cmd])
            if not ok:
                ok_all = False
                last = msg
                break
        if ok_all:
            return True, ""
    return False, locals().get("last", "提权不可用")


def repair_dfu_access() -> Tuple[bool, str]:
    tmp = ""
    try:
        with tempfile.NamedTemporaryFile(
                "w", suffix=".rules", delete=False, encoding="utf-8") as fh:
            fh.write(_DFU_RULE_TEXT)
            tmp = fh.name
        cmds = (f"install -m 644 {tmp} {_DFU_RULE_PATH}",
                "udevadm control --reload-rules",
                "udevadm trigger")
        return _apply_privileged(cmds)
    except Exception as exc:                     # noqa: BLE001
        return False, f"{exc.__class__.__name__}: {exc}"
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def ensure_dfu_access(repair: bool = True) -> str:
    blocker = preflight_dfu_access()
    if not blocker:
        return ""
    if not repair or not available():
        return blocker
    ok, message = repair_dfu_access()
    if not ok:
        return f"{blocker}\n\n自动提权安装 udev 规则失败：{message}"
    blocker = preflight_dfu_access()
    if not blocker:
        return ""
    return ("已以管理员权限安装 udev 规则，但检查仍未通过；"
            "若设备已插着，请重新插拔后重试。\n" + blocker)


def erase_license_sector(*, progress: Optional[Callable[[str], None]] = None,
                         appear_timeout_s: float = DFU_APPEAR_TIMEOUT_S) -> str:
    """等 0483:df11 → 擦扇区 6 → leave(reset)。返回给人看的一句话。"""
    if not available():
        raise DfuError(f"DFU 擦除不可用：{backend_status()}")
    blocker = ensure_dfu_access()
    if blocker:
        raise DfuError(blocker)

    note = progress or (lambda _m: None)
    note("等待 DFU 设备（0483:df11）…")
    deadline = time.monotonic() + max(0.0, float(appear_timeout_s))
    denied = False
    session = None
    while time.monotonic() < deadline:
        dev = find_device()
        if dev is not None:
            try:
                session = DfuDevice(dev).open()
                break
            except Exception as exc:             # noqa: BLE001
                text = str(exc).lower()
                if "access" not in text and "permission" not in text \
                        and "errno 13" not in text:
                    raise
                denied = True
                session = None
        time.sleep(0.2)
    if session is None:
        if denied:
            raise DfuError(
                "DFU 设备存在但当前用户打不开（Access denied）。\n"
                "⚠ 板子现在停在 ROM bootloader。恢复：拔掉 USB 与电源，静置 2 s "
                "后重新上电（不要按住 BOOT）。\n" + _UDEV_FIX)
        raise DfuError(
            f"{appear_timeout_s:.0f}s 内没等到 DFU 设备（0483:df11）—— 检查 USB 线；"
            "进 DFU 失败时按住 BOOT 再上电")

    try:
        note("擦除授权扇区 6 (0x080C0000)…")
        session.erase_sector_verified(LICENSE_SECTOR_START, note=note)
        note("授权扇区已擦除")
        return "授权扇区 6 已擦除"
    finally:
        # 失败也要把板子拉出 DFU；留在 bootloader 看起来就是坏了。
        try:
            session.leave(reset=True)
        except Exception:                        # noqa: BLE001
            pass
