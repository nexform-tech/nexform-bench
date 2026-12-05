# -*- coding: utf-8 -*-
"""整臂收尾后：擦除激活（DFU 擦授权扇区 6）。

本项排在 `arm.finalizer`（order 990）之后，作为出厂流程的最后一步：
调用 `items/_common/erase_license_tool.py`（单文件独立版「擦除激活」脚本），
把 `0x080C0000` 的许可证记录擦掉，设备回到未激活。

⚠ 擦除不可逆，但只影响许可证，不烧应用固件、不动参数区。
   擦除后设备需要重新「激活」才能恢复授权。

安全：

- `arm.finalizer` 会**保持使能**；本项在调用脚本前先让操作员确认已支撑，
  脚本以 `--disable` 失能，并回读确认确实失能后才进 DFU。
- 脚本自己做 DFU 权限预检；打不开 `0483:df11` 时**绝不进入 DFU**，否则
  板子会卡在 ROM bootloader。
- 脚本擦完会轮询重连并回读 0x2F：`state == 0` 且 UID 是同一块板。
"""

import subprocess
import sys
from pathlib import Path

ITEM = {
    "id": "arm.erase_license",
    "title": "整臂收尾后：擦除激活（DFU）",
    "domain": "arm",
    "order": 1000,
    "requires": ["stm32"],
    "description": "调用擦除激活脚本，DFU 擦除授权扇区 6；不可逆，回读 state==0 验证。",
    "timeout_s": 300,
    "manual_judgement": True,
    "criteria": {
        "port": "",
        "timeout": 60.0,
        # arm.finalizer 保持使能；擦除前默认自动失能（先确认已支撑）。
        "disable": True,
        "force": False,
        "repair": True,
    },
}

#: 单文件独立版擦除激活脚本（与测试项脚本目录里的「擦除激活.py」同源）。
TOOL = Path(__file__).resolve().parents[1] / "_common" / "erase_license_tool.py"


def _configured_port() -> str:
    """config/hardware.yaml 的 arm.port（存在才算），没配就交给脚本自动探测。"""
    try:
        from _common import bench_hw

        value = str((bench_hw.section("arm") or {}).get("port") or "").strip()
        return value if value and Path(value).exists() else ""
    except Exception:                            # noqa: BLE001 —— 配置缺失不挡运行
        return ""


def run(ctx):
    if ctx.fake:
        ctx.info("fake：跳过擦除激活")
        return ctx.pass_("fake 擦除激活")

    if not TOOL.is_file():
        return ctx.fail(f"缺少擦除激活脚本：{TOOL}")

    port = str(ctx.criteria("port", "") or _configured_port())
    timeout = float(ctx.criteria("timeout", 60.0))
    cmd = [sys.executable, str(TOOL), "--yes", "--timeout", f"{timeout:g}"]
    if bool(ctx.criteria("disable", True)):
        cmd.append("--disable")
    if bool(ctx.criteria("force", False)):
        cmd.append("--force")
    if not bool(ctx.criteria("repair", True)):
        cmd.append("--no-repair")
    if port:
        cmd += ["--port", port]

    ctx.info(f"脚本：{TOOL}")
    ctx.info("命令：" + " ".join(cmd[1:]))

    # 脚本以 --yes 运行（跳过它自己的确认），两次人工确认放在这里，走界面。
    if not ctx.confirm("整臂收尾后保持使能；确认已支撑、可以失能？", default=False):
        return ctx.fail("操作者取消（未失能、未进 DFU）")
    if not ctx.confirm("确认擦除激活？不可逆，设备将回到未激活状态。", default=False):
        return ctx.fail("操作者取消（未进 DFU）")

    proc = subprocess.Popen(
        cmd, cwd=str(TOOL.parent), text=True, bufsize=1,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )

    def _on_stop(_reason: str) -> None:
        if proc.poll() is None:
            try:
                proc.terminate()
            except Exception:                    # noqa: BLE001
                pass

    ctx.on_safety_stop(_on_stop)
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            text = line.rstrip()
            if text:
                ctx.info(text)
        code = proc.wait()
    finally:
        ctx.clear_safety_stop()
        if proc.poll() is None:
            proc.kill()

    if code == 0:
        return ctx.pass_("擦除激活完成：设备已回到未激活（state=0）")
    if code == 2:
        return ctx.fail("擦除激活执行前错误（脚本退出码 2）")
    return ctx.fail(f"擦除激活失败（脚本退出码 {code}）")


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
