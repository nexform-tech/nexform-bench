# -*- coding: utf-8 -*-
"""LiteArm STM32 控制板固件烧录（pyocd / DAPLink SWD）。

只走 DAPLink/CMSIS-DAP 探针，不经过 DFU：

    pyocd 连接探针 → 擦除/编程/校验 → 复位运行
    → 可选：等 LiteArm CDC 重枚举并读固件版本

支持 ``.bin``（需地址）/ ``.hex`` / ``.elf``。烧录期间 SWD halt 会停 TIM3，
电机约 100 ms 内松力；因此已使能时默认拒绝烧录。烧录会擦除固件覆盖范围内的
Flash 扇区，**不可逆**；请确认手头有可回滚的旧固件。
"""
from __future__ import annotations

import shutil
import struct
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from ..paths import is_frozen
from .config import load_tool_config
from .report import Context
from .sdk import list_cdc_ports

DEFAULT_FLASH_ADDR = 0x08000000
FLASH_SIZE = 0x100000
LINKED_FLASH_SIZE = 768 * 1024
DEFAULT_TARGET = "stm32h723xx"
DEFAULT_FREQUENCY = "400k"
DEFAULT_CONNECT = "attach"
DEFAULT_WAIT_S = 20.0
FLASH_TIMEOUT_S = 300.0


@dataclass(frozen=True)
class FirmwareFile:
    path: Path
    size: int
    is_bin: bool
    data: Optional[bytes] = None


def check_firmware_file(path: Path) -> FirmwareFile:
    if not path.is_file():
        raise ValueError(f"固件文件不存在：{path}")
    suffix = path.suffix.lower()
    if suffix not in (".bin", ".hex", ".elf"):
        raise ValueError(f"只接受 .bin/.hex/.elf（当前 {suffix or '无后缀'}）：{path}")
    size = path.stat().st_size
    if size == 0:
        raise ValueError(f"固件文件为空：{path}")
    if suffix != ".bin":
        # .hex/.elf 的文件大小不是镜像大小，不套 Flash 上限。
        return FirmwareFile(path, size, False, None)
    data = path.read_bytes()
    if len(data) > FLASH_SIZE:
        raise ValueError(f"固件 {len(data)} 字节超过芯片 Flash {FLASH_SIZE} 字节：{path}")
    return FirmwareFile(path, len(data), True, data)


def vector_table_warnings(data: bytes) -> List[str]:
    """STM32 向量表粗检；只警告，不阻断。"""
    warnings: List[str] = []
    if len(data) < 8:
        warnings.append("固件小于 8 字节，无法检查向量表。")
        return warnings
    sp, reset = struct.unpack_from("<II", data, 0)
    if not 0x20000000 <= sp <= 0x24080000:
        warnings.append(
            f"向量表初值 SP=0x{sp:08X} 不像 STM32H7 RAM 地址，请确认 bin 是否正确。")
    if not DEFAULT_FLASH_ADDR <= reset < DEFAULT_FLASH_ADDR + FLASH_SIZE:
        warnings.append(
            f"复位向量=0x{reset:08X} 不在 0x08000000..0x080FFFFF，"
            "请确认 bin 是应用固件而不是别的镜像。")
    return warnings


def check_address(text: str) -> int:
    value = int(str(text), 0)
    if not DEFAULT_FLASH_ADDR <= value < DEFAULT_FLASH_ADDR + FLASH_SIZE:
        raise ValueError(
            f"0x{value:08X} 不在 STM32H7 内部 Flash "
            f"0x{DEFAULT_FLASH_ADDR:08X}.."
            f"0x{DEFAULT_FLASH_ADDR + FLASH_SIZE - 1:08X}")
    return value


def find_pyocd(explicit: str = "") -> str:
    if explicit:
        return explicit if Path(explicit).is_file() else ""
    found = shutil.which("pyocd") or ""
    if found:
        return found
    local = Path.home() / ".local" / "bin" / "pyocd"
    return str(local) if local.is_file() else ""


def run_pyocd(ctx: Context, command: List[str], *, should_stop=None) -> tuple:
    ctx.info("$ " + " ".join(command))
    try:
        proc = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace")
    except FileNotFoundError as exc:
        return 127, str(exc)
    except OSError as exc:
        return 126, str(exc)

    deadline = time.monotonic() + FLASH_TIMEOUT_S
    try:
        while True:
            try:
                output, _stderr = proc.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                if should_stop is not None:
                    should_stop()                # 停止/急停时抛异常，下面统一收尾
                if time.monotonic() > deadline:
                    proc.kill()
                    output, _stderr = proc.communicate()
                    if output:
                        print(output, end="" if output.endswith("\n") else "\n",
                              flush=True)
                    return 124, output or ""
    except BaseException:
        ctx.warn("收到停止请求，正在终止 pyocd…")
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
        raise

    output = output or ""
    if output:
        print(output, end="" if output.endswith("\n") else "\n", flush=True)
    return proc.returncode, output


def wait_for_cdc(expected_port: str, before: set, timeout: float,
                 *, should_stop=None) -> Optional[str]:
    """等原 CDC 口回来，或等一个新出现的 1d50:606f 端口。"""
    deadline = time.monotonic() + timeout
    last_note = 0.0
    while time.monotonic() < deadline:
        if should_stop is not None:
            should_stop()
        ports = list_cdc_ports()
        if expected_port and expected_port in ports:
            return expected_port
        new_ports = [port for port in ports if port not in before]
        if len(new_ports) == 1:
            return new_ports[0]
        if len(new_ports) > 1:
            return None
        now = time.monotonic()
        if now - last_note >= 5.0:
            last_note = now
        time.sleep(0.5)
    return None


def _check_enabled_best_effort(ctx: Context, litearm, port: str,
                               disable: bool) -> bool:
    """烧录前尽力确认未使能；SWD 烧录不依赖应用运行。"""
    if not port:
        if len(list_cdc_ports()) > 1:
            ctx.step("使能预检", False,
                     "发现多个 LiteArm CDC；请显式指定端口")
            return False
        ctx.warn("未检测到 LiteArm CDC（应用可能未运行）；SWD 烧录不需要应用，继续")
        return True
    try:
        arm = litearm.Arm(port).connect()
    except Exception as exc:                     # noqa: BLE001
        ctx.warn(f"连接 {port} 失败：{exc}；SWD 烧录不需要应用，继续")
        return True
    try:
        try:
            state = arm.get_state(refresh=True, timeout=1.0).value
        except Exception as exc:                 # noqa: BLE001
            ctx.warn(f"读取状态帧失败：{exc}（继续，请自行确认机械臂未使能）")
            return True
        if not (state and state.enabled):
            return ctx.step("使能预检", True, "未使能，可烧录")
        if not disable:
            ctx.step(
                "使能预检", False,
                "机械臂处于使能状态，拒绝 SWD 烧录（halt 会让电机松力）。"
                "请先支撑住机械臂并手动失能，或加 --disable（有负载会下垂）")
            return False
        ctx.warn("机械臂已使能，按 --disable 执行失能；请确认已支撑")
        if not ctx.confirm("确认已支撑、可以失能？", default=False):
            return False
        try:
            arm.disable()
            time.sleep(0.3)
            state = arm.get_state(refresh=True, timeout=1.0).value
        except Exception as exc:                 # noqa: BLE001
            ctx.step("失能", False, str(exc))
            return False
        if state and state.enabled:
            ctx.step("使能预检", False, "disable 后仍报告 enabled，拒绝烧录")
            return False
        return ctx.step("失能", True, "已失能")
    finally:
        try:
            arm.close()
        except Exception:                        # noqa: BLE001
            pass


def run(ctx: Context, *, firmware: str, target: str = "",
        probe: str = "", frequency: str = "",
        connect: str = "", addr: str = "",
        pyocd_path: str = "", port: str = "", disable: bool = False,
        wait_s: float = DEFAULT_WAIT_S, sdk_src: str = "",
        should_stop=None) -> dict:
    """执行烧录；返回 ``{ok, detail, data}``。空参数取 production.yaml。"""
    cfg = load_tool_config(ctx).flash
    target = target or str(cfg.get("target") or DEFAULT_TARGET)
    frequency = frequency or str(cfg.get("frequency") or DEFAULT_FREQUENCY)
    connect = connect or str(cfg.get("connect") or DEFAULT_CONNECT)
    addr = addr or str(cfg.get("addr") or hex(DEFAULT_FLASH_ADDR))
    pyocd_path = pyocd_path or str(cfg.get("pyocd") or "")
    try:
        address_value = check_address(addr)
    except ValueError as exc:
        ctx.step("写入地址", False, str(exc))
        return {"ok": False, "detail": str(exc), "data": {}}
    ctx.step("写入地址", True, addr)

    bin_path = Path(firmware).expanduser()
    try:
        fw = check_firmware_file(bin_path)
    except ValueError as exc:
        ctx.step("固件文件", False, str(exc))
        return {"ok": False, "detail": str(exc), "data": {}}
    ctx.step("固件文件", True, f"{fw.path}（{fw.size} 字节）")
    if fw.is_bin and fw.data is not None:
        if fw.size > LINKED_FLASH_SIZE:
            ctx.warn(f"固件 {fw.size} 字节超过链接区 {LINKED_FLASH_SIZE} 字节，"
                     "可能覆盖参数区/许可证区，请确认这是有意为之")
        for warning in vector_table_warnings(fw.data):
            ctx.warn(warning)

    if is_frozen():
        pyocd = sys.executable
        ctx.step("pyocd", True, "内置 pyocd（冻结包）")
    else:
        pyocd = find_pyocd(pyocd_path)
        if not pyocd:
            ctx.step("pyocd", False,
                     "未找到；请安装 pyocd（pip install pyocd）或用 --pyocd 指定")
            return {"ok": False, "detail": "未找到 pyocd", "data": {}}
        ctx.step("pyocd", True, pyocd)

    # 使能预检（best effort；SWD 烧录不依赖应用）
    before_ports = set(list_cdc_ports())
    original_port = port or (
        next(iter(before_ports)) if len(before_ports) == 1 else "")
    litearm = None
    try:
        from .sdk import add_sys_path, find_litearm_root, import_litearm
        root = find_litearm_root(sdk_src)
        if root is not None:
            add_sys_path(root)
        litearm = import_litearm()
    except Exception as exc:                     # noqa: BLE001
        ctx.warn(f"未找到 litearm-python，跳过使能预检（{exc}）")
    if litearm is None:
        ctx.warn("SWD 烧录不依赖 SDK，继续")
    elif not _check_enabled_best_effort(ctx, litearm, original_port, disable):
        return {"ok": False, "detail": "使能预检未通过，拒绝烧录", "data": {}}

    ctx.info("通道     : DAPLink / pyocd（SWD）")
    ctx.info(f"target   : {target}，时钟 {frequency}，connect={connect}")
    if probe:
        ctx.info(f"探针     : {probe}")
    ctx.info(f"固件     : {fw.path}（{fw.size} 字节）")
    if fw.is_bin:
        ctx.info(f"写入地址 : {args_addr(address_value)}")
    ctx.info("影响     : 擦除并写入固件覆盖范围内的 Flash 扇区，不可逆。")
    ctx.info("           SWD halt 会停 TIM3，电机约 100 ms 内松力。")
    if not ctx.confirm("确认烧录？", default=False):
        return {"ok": False, "detail": "操作者取消", "data": {}}

    command = [pyocd, "flash", "-t", target, "-f", frequency, "-M", connect]
    if probe:
        command.extend(["-u", probe])
    if fw.is_bin:
        command.extend(["-a", addr])
    command.append(str(fw.path))
    if is_frozen():
        command = [sys.executable, "--run-pyocd", *command[1:]]
    code, output = run_pyocd(ctx, command, should_stop=should_stop)
    if code == 124:
        ctx.step("烧录", False, f"pyocd 超过 {FLASH_TIMEOUT_S:.0f} s 未结束")
        return {"ok": False, "detail": "pyocd 烧录超时", "data": {}}
    if code != 0:
        ctx.step("烧录", False, f"pyocd 退出码 {code}")
        return {"ok": False, "detail": f"pyocd 烧录失败（退出码 {code}）", "data": {}}
    if "error" in (output or "").lower():
        ctx.warn("pyocd 退出码 0，但输出含 error 字样；请复核上面的日志")
    ctx.step("烧录", True, "pyocd flash 完成（擦除/编程/校验）")

    new_port = wait_for_cdc(original_port, before_ports, wait_s,
                            should_stop=should_stop)
    if not new_port:
        ctx.warn(f"{wait_s:.0f} s 内未出现 LiteArm CDC (1d50:606f)；"
                 "烧录已由 pyocd 校验通过，应用可能未启动或 USB 线未接")
        return {"ok": True, "detail": "烧录成功（未回读到 CDC 版本）",
                "data": {"firmware": fw.path.name, "size": fw.size}}
    if litearm is None:
        return {"ok": True, "detail": "烧录成功（未回读版本）",
                "data": {"firmware": fw.path.name, "size": fw.size}}
    try:
        verified = litearm.Arm(new_port).connect()
    except Exception as exc:                     # noqa: BLE001
        ctx.warn(f"设备已回到 {new_port}，但读取固件版本失败：{exc}")
        return {"ok": True, "detail": "烧录成功（版本回读失败）",
                "data": {"firmware": fw.path.name}}
    try:
        firmware_version = str(getattr(verified, "firmware", "?"))
        ctx.step("验证", True, f"{new_port}，固件 {firmware_version}，"
                               f"{getattr(verified, 'n', '?')} 关节")
        return {"ok": True, "detail": f"烧录成功：固件 {firmware_version}",
                "data": {"firmware": fw.path.name, "version": firmware_version,
                         "port": new_port}}
    finally:
        try:
            verified.close()
        except Exception:                        # noqa: BLE001
            pass


def args_addr(value: int) -> str:
    return f"0x{value:08X}"
