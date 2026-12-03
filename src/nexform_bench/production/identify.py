# -*- coding: utf-8 -*-
"""LiteArm 机械臂参数辨识（无 GUI 命令行版）。

流程：

    串口枚举/选择 → litearm-cpp ``fw`` 固件握手（校验 7J）→ reset → enable
    → ``10_identify --go``（傅里叶激励）→ 定位并导出 ``SN_*.yaml``

判据：握手成功要求退出码 0 且输出
``firmware: LitearmX.Y.Z-7J | n = 7``；辨识成功要求 ``10_identify`` 退出码 0
且输出目录里出现 ``SN_*.yaml``。

依赖已构建的 litearm-cpp 工具（``scripts/build_sdk.py``，产物 ``10_identify``
与 ``litearm-cpp``）；可用 ``--bin-dir`` / ``NEXFORM_BENCH_IDENT_BIN_DIR`` /
``config/production.yaml`` 的 ``identify.bin_dir`` 指定。

安全：辨识期间机械臂按傅里叶轨迹运动。reset 可能短暂失去保持力矩；请托住
机械臂、清空工作区并确认急停可用。
"""
from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, List, Optional

from .config import load_tool_config
from .report import Context

LITEARM_VID = 0x1D50
LITEARM_PID = 0x606F
IDENTIFY_EXE = "10_identify"
CLI_EXE = "litearm-cpp"

DEFAULT_CYCLES = 3
MIN_CYCLES = 3
MAX_CYCLES = 99
PROBE_TIMEOUT_S = 12.0
PREPARE_TIMEOUT_S = 20.0
TERMINATE_GRACE_S = 3.0
RESULT_GLOB = "SN_*.yaml"
DEFAULT_OUTPUT_DIRNAME = "ident_result"

DEFAULT_REPO = Path.home() / "litearm-ident-gui"
ENV_REPO = "NEXFORM_BENCH_IDENT_REPO"
ENV_BIN_DIR = "NEXFORM_BENCH_IDENT_BIN_DIR"

_FIRMWARE_RE = re.compile(r"firmware:\s*(\S+)")
_JOINTS_RE = re.compile(r"\bn\s*=\s*(\d+)")
_FIRMWARE_VERSION_RE = re.compile(r"^Litearm(\d+)\.(\d+)\.(\d+)-(7J|1J)$")

SN_DYNAMICS_KEYS = (
    "m", "cmx", "cmy", "cmz",
    "ixx", "ixy", "ixz", "iyy", "iyz", "izz",
    "fv", "fv2", "fv3", "fc0", "fc1", "jm",
)
SN_BLOCK_COUNT = 7
_BLOCK_RE = re.compile(r"dynamics_parameters:")
_KEY_RE = re.compile(r"^\s*([A-Za-z0-9_]+)\s*:")


@dataclass(frozen=True)
class SerialPort:
    device: str
    description: str = ""
    vid: Optional[int] = None
    pid: Optional[int] = None

    @property
    def is_litearm_hint(self) -> bool:
        return self.vid == LITEARM_VID and self.pid == LITEARM_PID

    def label(self) -> str:
        name = self.description.strip()
        if not name or name.lower() == "n/a":
            name = self.device
        elif self.device not in name and name != os.path.basename(self.device):
            name = f"{name} ({self.device})"
        hint = "  [LiteArm CDC 1d50:606f]" if self.is_litearm_hint else ""
        return f"{name}{hint}"


def list_serial_ports() -> List[SerialPort]:
    try:
        from serial.tools import list_ports
    except ImportError:
        patterns = (
            ["/dev/cu.usbmodem*", "/dev/cu.usbserial*"]
            if sys.platform == "darwin"
            else ["/dev/ttyACM*", "/dev/ttyUSB*", "/dev/ttyTHS*"])
        devices: List[str] = []
        for pattern in patterns:
            devices.extend(glob.glob(pattern))
        return [SerialPort(device=path) for path in sorted(set(devices))]

    ports: List[SerialPort] = []
    for info in list_ports.comports():
        ports.append(SerialPort(
            device=str(info.device),
            description=str(getattr(info, "description", "") or ""),
            vid=getattr(info, "vid", None),
            pid=getattr(info, "pid", None)))
    ports.sort(key=lambda item: (not item.is_litearm_hint, item.device.lower()))
    return ports


def choose_port(ports: List[SerialPort], requested: str = "",
                *, interactive: bool = True) -> Optional[str]:
    if requested:
        return requested
    hinted = [port for port in ports if port.is_litearm_hint]
    if len(hinted) == 1:
        return hinted[0].device
    if not ports:
        if not interactive or not sys.stdin.isatty():
            return None
        text = input("未发现串口，请输入设备路径（如 /dev/ttyACM0）：").strip()
        return text or None
    if not interactive or not sys.stdin.isatty():
        return None
    print("可用串口：")
    for index, port in enumerate(ports, start=1):
        print(f"  {index}) {port.label()}")
    while True:
        text = input(f"选择串口 [1-{len(ports)}]（回车默认 1）：").strip()
        if not text:
            return ports[0].device
        if text.isdigit() and 1 <= int(text) <= len(ports):
            return ports[int(text) - 1].device


# ── 工具发现 ────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Toolchain:
    bin_dir: Optional[Path]
    identify: Optional[Path]
    cli: Optional[Path]

    @property
    def usable(self) -> bool:
        return self.identify is not None and self.cli is not None

    def missing_summary(self) -> str:
        missing = []
        if self.identify is None:
            missing.append(IDENTIFY_EXE)
        if self.cli is None:
            missing.append(CLI_EXE)
        return "、".join(missing)


def _exe_name(base: str) -> str:
    return f"{base}.exe" if os.name == "nt" else base


def _repo_roots(repo: Optional[Path]) -> List[Path]:
    roots: List[Path] = []
    if repo is not None:
        roots.append(repo)
    env_repo = os.environ.get(ENV_REPO, "").strip()
    if env_repo:
        roots.append(Path(env_repo).expanduser())
    roots.append(DEFAULT_REPO)
    roots.append(Path.cwd())
    roots.append(Path.cwd().parent)
    unique: List[Path] = []
    for root in roots:
        try:
            resolved = root.resolve()
        except OSError:
            continue
        if resolved not in unique:
            unique.append(resolved)
    return unique


def _candidate_bin_dirs(preferred: str, repo: Optional[Path]) -> Iterable[Path]:
    if preferred:
        root = Path(preferred).expanduser()
        yield root
        for child in ("build", "build/Release", "build/Debug", "build/examples"):
            yield root / child
    env_dir = os.environ.get(ENV_BIN_DIR, "").strip()
    if env_dir:
        yield Path(env_dir).expanduser()
    for root in _repo_roots(repo):
        base = root / "sdk" / "litearm-cpp"
        for child in ("build", "build/Release", "build/Debug", "build/examples"):
            yield base / child
        yield root / "litearm-cpp-dynid" / "build"
        yield root / "litearm-cpp" / "build"
        yield root / "build"


def _find_in_dir(directory: Path, base: str) -> Optional[Path]:
    candidate = directory / _exe_name(base)
    if not candidate.is_file():
        return None
    if os.name != "nt" and not os.access(candidate, os.X_OK):
        return None
    return candidate


def discover_tools(preferred: str = "", repo: Optional[Path] = None) -> Toolchain:
    searched = set()
    found_identify = None
    found_cli = None
    found_dir = None
    for directory in _candidate_bin_dirs(preferred, repo):
        try:
            directory = directory.resolve()
        except OSError:
            continue
        if directory in searched:
            continue
        searched.add(directory)
        identify = _find_in_dir(directory, IDENTIFY_EXE)
        cli = _find_in_dir(directory, CLI_EXE)
        if identify is not None and found_identify is None:
            found_identify = identify
            found_dir = directory
        if cli is not None and found_cli is None:
            found_cli = cli
            if found_dir is None:
                found_dir = directory
        if found_identify is not None and found_cli is not None:
            break
    if found_identify is None:
        path = shutil.which(IDENTIFY_EXE)
        if path:
            found_identify = Path(path)
            found_dir = found_dir or found_identify.parent
    if found_cli is None:
        path = shutil.which(CLI_EXE)
        if path:
            found_cli = Path(path)
            found_dir = found_dir or found_cli.parent
    return Toolchain(found_dir, found_identify, found_cli)


def find_repo_asset(bin_dir: Optional[Path], repo: Optional[Path],
                    relative: str) -> Optional[Path]:
    roots: List[Path] = []
    if bin_dir is not None:
        roots.extend([bin_dir, bin_dir.parent, bin_dir.parent.parent])
    for root in _repo_roots(repo):
        roots.append(root / "sdk" / "litearm-cpp")
        roots.append(root)
    seen = set()
    for root in roots:
        try:
            root = root.resolve()
        except OSError:
            continue
        if root in seen:
            continue
        seen.add(root)
        candidate = root / relative
        if candidate.is_file():
            return candidate
    return None


# ── 固件握手 ────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class ProbeResult:
    is_litearm: bool
    firmware: str = ""
    joints: Optional[int] = None
    detail: str = ""


def parse_probe_output(stdout: str, returncode: int,
                       stderr: str = "") -> ProbeResult:
    firmware = ""
    match = _FIRMWARE_RE.search(stdout)
    if match:
        firmware = match.group(1).strip()
    joints = None
    joint_match = _JOINTS_RE.search(stdout)
    if joint_match:
        joints = int(joint_match.group(1))

    variant = _FIRMWARE_VERSION_RE.match(firmware.strip())
    if returncode == 0 and firmware.startswith("Litearm") and variant:
        detail = f"{firmware}（{variant.group(4)}，{joints} 关节）" if joints else firmware
        return ProbeResult(True, firmware, joints, detail)

    if returncode != 0:
        lines = [line.strip() for line in (stderr or stdout).splitlines() if line.strip()]
        reason = lines[-1] if lines else f"退出码 {returncode}"
        lowered = reason.lower()
        if "未找到 STM32 CDC" in reason or "未找到" in reason:
            reason = "不是 litearm-stm32（握手失败）"
        elif "过旧" in reason or "version" in lowered:
            reason = f"固件版本不满足要求（需要 Litearm >= 1.5.0）：{reason}"
        elif any(word in lowered for word in ("permission", "access", "no such file")):
            reason = f"无法打开串口（权限或设备不存在）：{reason}"
        elif "占用" in reason or "flock" in lowered or "busy" in lowered:
            reason = f"串口已被占用：{reason}"
        elif "无应答" in reason or "超时" in reason or "timeout" in lowered:
            reason = f"设备无应答：{reason}"
        return ProbeResult(False, firmware, joints, f"握手失败：{reason}")
    return ProbeResult(False, firmware, joints,
                       "不是 litearm-stm32（未返回 Litearm 固件版本）")


def run_capture(command: List[str], *, timeout: float,
                cwd: Optional[Path] = None) -> tuple:
    try:
        completed = subprocess.run(
            command, cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return completed.returncode, completed.stdout or ""
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", "replace")
        return 124, output
    except FileNotFoundError as exc:
        return 127, str(exc)
    except OSError as exc:
        return 126, str(exc)


def probe_device(ctx: Context, cli: Path, port: str) -> ProbeResult:
    command = [str(cli), "--port", port, "fw"]
    ctx.info("$ " + " ".join(command))
    code, output = run_capture(command, timeout=PROBE_TIMEOUT_S, cwd=cli.parent)
    if output:
        ctx.info(output.rstrip())
    if code == 124:
        return ProbeResult(False, "", None, "检测超时（设备无响应）")
    return parse_probe_output(output, code, "")


def run_prepare(ctx: Context, cli: Path, port: str, action: str) -> tuple:
    label = "复位" if action == "reset" else "使能"
    command = [str(cli), "--port", port, action]
    ctx.info("$ " + " ".join(command))
    code, output = run_capture(command, timeout=PREPARE_TIMEOUT_S, cwd=cli.parent)
    if output:
        ctx.info(output.rstrip())
    if code == 0:
        return True, f"{label}完成"
    if code == 124:
        return False, f"{label}超时（设备无响应）"
    return False, f"{label}失败（退出码 {code}）"


# ── SN 模板与导出 ───────────────────────────────────────────────────────────
def validate_sn_template(path: Path) -> List[str]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ValueError(f"无法读取 SN 模板：{path}\n{exc}") from exc

    lines = text.splitlines()
    blocks: List[set] = []
    for index, line in enumerate(lines):
        if not _BLOCK_RE.search(line):
            continue
        base_indent = len(line) - len(line.lstrip())
        child_indent = None
        keys = set()
        for following in lines[index + 1:]:
            if not following.strip():
                continue
            indent = len(following) - len(following.lstrip())
            if indent <= base_indent:
                break
            if child_indent is None:
                child_indent = indent
            if indent == child_indent:
                key = _KEY_RE.match(following)
                if key:
                    keys.add(key.group(1))
        blocks.append(keys)

    errors: List[str] = []
    warnings: List[str] = []
    if len(blocks) != SN_BLOCK_COUNT:
        errors.append(f"dynamics_parameters 块数量为 {len(blocks)}，"
                      f"需要 {SN_BLOCK_COUNT} 个")
    expected = set(SN_DYNAMICS_KEYS)
    for number, keys in enumerate(blocks, start=1):
        missing = expected - keys
        extra = keys - expected
        if missing:
            errors.append(f"第 {number} 块缺少：{', '.join(sorted(missing))}")
        if extra:
            warnings.append(f"第 {number} 块含额外键（将被忽略）："
                            f"{', '.join(sorted(extra))}")
    if errors:
        raise ValueError("SN 模板格式不正确：\n" + "\n".join(errors))
    return warnings


def timestamp_suffix() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def find_result_yaml(directory: Path) -> Optional[Path]:
    try:
        candidates = [path for path in directory.glob(RESULT_GLOB) if path.is_file()]
    except OSError:
        return None
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)


def unique_path(destination: Path) -> Path:
    destination = destination.expanduser()
    if not destination.exists():
        return destination
    for number in range(2, 1000):
        candidate = destination.parent / f"{destination.stem}_{number}{destination.suffix}"
        if not candidate.exists():
            return candidate
    raise OSError(f"无法为 {destination} 找到不冲突的文件名")


def export_yaml(source: Path, destination: Path) -> Path:
    destination = destination.expanduser()
    if destination.suffix == "":
        destination = destination.with_suffix(".yaml")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.resolve() != destination.resolve():
        shutil.copy2(source, destination)
    return destination


def resolve_destination(output_arg: str) -> tuple:
    """``--output`` → (目标文件, 是否自动命名)。"""
    if not output_arg:
        return (Path.cwd() / DEFAULT_OUTPUT_DIRNAME / f"SN_{timestamp_suffix()}.yaml",
                True)
    path = Path(output_arg).expanduser()
    is_dir = path.is_dir() or (
        not path.exists()
        and (output_arg.endswith(os.sep)
             or path.suffix.lower() not in (".yaml", ".yml")))
    if is_dir:
        return path / f"SN_{timestamp_suffix()}.yaml", True
    return path, False


def run_identify(ctx: Context, identify: Path, arguments: List[str], *,
                 should_stop=None) -> tuple:
    """流式运行 10_identify，返回 (退出码, 日志尾部, 用时秒)。"""
    program = str(identify)
    args = list(arguments)
    stdbuf = shutil.which("stdbuf") if os.name != "nt" else None
    if stdbuf:
        args = ["-oL", "-eL", program, *args]
        program = stdbuf
    ctx.info("$ " + " ".join([str(identify), *arguments]))
    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            [program, *args], cwd=str(identify.parent),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1)
    except OSError as exc:
        return 126, str(exc), 0.0

    tail: List[str] = []
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            if should_stop is not None:
                should_stop()                    # 停止/急停时抛异常，下面统一收尾
            sys.stdout.write(line)
            sys.stdout.flush()
            tail.append(line)
            if len(tail) > 400:
                del tail[:200]
        code = proc.wait()
    except BaseException:
        ctx.warn("收到停止请求，正在终止辨识进程…")
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=TERMINATE_GRACE_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        raise
    return code, "".join(tail), time.monotonic() - started


def run(ctx: Context, *, port: str = "", cycles: int = DEFAULT_CYCLES,
        output: str = "", sn_template: str = "", coeffs: str = "",
        home_first: bool = False, bin_dir: str = "", repo: str = "",
        keep_temp: bool = False, should_stop=None) -> dict:
    """执行参数辨识；返回 ``{ok, detail, data}``。空路径取 production.yaml。"""
    cfg = load_tool_config(ctx).identify
    bin_dir = bin_dir or str(cfg.get("bin_dir") or "")
    repo = repo or str(cfg.get("repo") or "")
    repo_path = Path(repo).expanduser() if repo else None
    tools = discover_tools(bin_dir, repo_path)
    if not tools.usable:
        ctx.step("工具", False, f"未找到 {tools.missing_summary()}")
        ctx.info("请先构建 litearm-cpp：python3 scripts/build_sdk.py，"
                 "或用 --bin-dir 指定含 10_identify 与 litearm-cpp 的目录")
        return {"ok": False, "detail": f"未找到 {tools.missing_summary()}",
                "data": {}}
    ctx.step("工具", True, f"10_identify={tools.identify}，litearm-cpp={tools.cli}")

    ports = list_serial_ports()
    selected = choose_port(ports, port, interactive=True)
    if not selected:
        ctx.step("串口", False, "未选择串口")
        return {"ok": False, "detail": "未选择串口", "data": {}}
    ctx.step("串口", True, selected)

    probe = probe_device(ctx, tools.cli, selected)
    if not probe.is_litearm:
        ctx.step("固件握手", False, probe.detail)
        return {"ok": False, "detail": probe.detail, "data": {}}
    variant = _FIRMWARE_VERSION_RE.match(probe.firmware.strip())
    if probe.joints != 7 or variant is None or variant.group(4) != "7J":
        ctx.step("固件握手", False,
                 f"10_identify 仅支持 7J 机械臂：{probe.detail}")
        return {"ok": False, "detail": "仅支持 7J 机械臂", "data": {}}
    ctx.step("固件握手", True, probe.detail)

    cycles = max(MIN_CYCLES, min(MAX_CYCLES, int(cycles)))
    template = None
    if sn_template:
        template = Path(sn_template).expanduser()
        if not template.is_file():
            ctx.step("SN 模板", False, f"文件不存在：{template}")
            return {"ok": False, "detail": "SN 模板不存在", "data": {}}
    else:
        template = find_repo_asset(tools.bin_dir, repo_path, "examples/SN.yaml")

    coeff_file = None
    if coeffs:
        coeff_file = Path(coeffs).expanduser()
        if not coeff_file.is_file():
            ctx.step("激励系数", False, f"文件不存在：{coeff_file}")
            return {"ok": False, "detail": "激励系数不存在", "data": {}}
    else:
        coeff_file = find_repo_asset(
            tools.bin_dir, repo_path, "examples/fourier_coeffs_default.txt")

    warnings: List[str] = []
    if template is not None:
        try:
            warnings = validate_sn_template(template)
        except ValueError as exc:
            ctx.step("SN 模板", False, str(exc))
            return {"ok": False, "detail": "SN 模板格式不正确", "data": {}}

    destination, auto_named = resolve_destination(output)
    if not auto_named and destination.suffix == "":
        destination = destination.with_suffix(".yaml")
    ctx.step("参数", True, f"{cycles} 轮/段，输出 {destination}")

    ctx.info("机械臂将先 reset（可能短暂失去保持力矩），再使能，并按傅里叶轨迹运动。")
    ctx.info("请确认工作区无人、机械臂已固定、急停按钮可用。")
    if not ctx.confirm("是否开始辨识？", default=False):
        return {"ok": False, "detail": "操作者取消", "data": {}}

    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        ctx.step("输出目录", False, f"不可写：{destination.parent}\n{exc}")
        return {"ok": False, "detail": "输出目录不可写", "data": {}}

    temp_dir: Optional[Path] = None
    try:
        ok, message = run_prepare(ctx, tools.cli, selected, "reset")
        if not ok:
            ctx.step("复位", False, message)
            return {"ok": False, "detail": message, "data": {}}
        ctx.step("复位", True, message)

        ok, message = run_prepare(ctx, tools.cli, selected, "enable")
        if not ok:
            ctx.step("使能", False, message)
            return {"ok": False, "detail": message, "data": {}}
        ctx.step("使能", True, message)

        try:
            temp_dir = Path(tempfile.mkdtemp(prefix="nexform_ident_"))
        except OSError as exc:
            ctx.step("临时目录", False, f"创建失败：{exc}")
            return {"ok": False, "detail": "临时目录创建失败", "data": {}}

        arguments = ["--port", selected, "--go", "--cycles", str(cycles),
                     "--output", str(temp_dir)]
        if template is not None:
            arguments.extend(["--sn-template", str(template)])
        if coeff_file is not None:
            arguments.extend(["--coeffs", str(coeff_file)])
        if home_first:
            arguments.append("--home-first")
        if template is None:
            ctx.warn("未找到 examples/SN.yaml，将使用 10_identify 的内置默认模板")
        if coeff_file is None:
            ctx.warn("未找到 examples/fourier_coeffs_default.txt，"
                     "将使用工具内置默认系数")
        for warning in warnings:
            ctx.warn(f"SN 模板警告：{warning}")

        try:
            code, tail, elapsed = run_identify(
                ctx, tools.identify, arguments, should_stop=should_stop)
        except KeyboardInterrupt:
            ctx.step("辨识", False, "已被用户终止")
            return {"ok": False, "detail": "已被用户终止", "data": {}}

        if code in (126, 127):
            ctx.step("辨识", False,
                     f"无法执行 10_identify（退出码 {code}）：请检查文件是否可执行")
            return {"ok": False, "detail": "10_identify 不可执行", "data": {}}
        if code != 0:
            ctx.step("辨识", False, f"失败（退出码 {code}）")
            if tail.strip():
                ctx.info("最后输出：")
                ctx.info(tail.strip()[-2000:])
            return {"ok": False, "detail": f"辨识失败（退出码 {code}）", "data": {}}

        yaml_path = find_result_yaml(temp_dir)
        if yaml_path is None:
            ctx.step("辨识", False, "结束但未找到 SN_*.yaml 输出")
            return {"ok": False, "detail": "未找到 SN_*.yaml 输出", "data": {}}
        ctx.step("辨识", True, f"完成，用时 {elapsed:.1f} s，结果 {yaml_path.name}")

        if auto_named:
            destination = unique_path(destination)
        elif destination.exists():
            ctx.warn(f"目标文件已存在：{destination}")
            destination = unique_path(destination)
            ctx.info(f"改用不冲突的文件名：{destination}")

        try:
            final = export_yaml(yaml_path, destination)
        except OSError as exc:
            keep_temp = True
            ctx.step("导出", False,
                     f"写入失败：{exc}（临时结果保留在 {yaml_path}）")
            return {"ok": False, "detail": "导出失败", "data": {}}
        ctx.step("导出", True, str(final))
        return {"ok": True, "detail": f"辨识完成：{final}",
                "data": {"yaml": str(final), "cycles": cycles,
                         "firmware": probe.firmware}}
    finally:
        if temp_dir is not None and not keep_temp:
            shutil.rmtree(temp_dir, ignore_errors=True)
