# -*- coding: utf-8 -*-
"""上位机入口：登录 → 执行框架主窗口。

    nexform-bench                  # 正常启动
    nexform-bench --fake           # 不碰硬件，强制本机占位服务
    nexform-bench --server URL     # 覆盖产线服务器地址
    nexform-bench --offscreen      # 离屏（自动化测试用）
"""
from __future__ import annotations

import argparse
import fnmatch
import importlib
import io
import os
import sys
from pathlib import Path

from ..config import load_config, use_local_mock


def _start_mock(cfg):
    """启动本机占位服务；端口被占用时改用临时端口。

    返回已启动的 `MockAuthServer`（此时 `cfg.server_base_url` 要改成它的
    **实际** URL），失败返回 None。端口占用最常见的原因是上一实例没退干净：
    继续用固定端口会连到一个不是本进程启动的服务，或连不上。
    """
    from ..mock_auth_server import MockAuthServer

    def build(port):
        return MockAuthServer(
            cfg.mock_users_file, cfg.mock_upload_dir,
            cfg.mock_host, port,
            product_models=cfg.server_product_models or None)

    mock = build(cfg.mock_port)
    try:
        mock.start()
        return mock
    except OSError as exc:
        print(f"本机占位服务端口 {cfg.mock_port} 不可用（{exc}）；"
              "改用临时端口。", file=sys.stderr)
    try:
        mock = build(0)
        mock.start()
        return mock
    except OSError as exc:                       # noqa: BLE001
        print(f"本机占位服务启动失败：{exc}\n"
              "可加 --no-mock-server 后手动启动服务。", file=sys.stderr)
        return None


def _parse_args(argv=None):
    ap = argparse.ArgumentParser(description="NexForm 出厂测试台上位机")
    ap.add_argument("--config", default="", help="配置文件，默认 config/bench.yaml")
    ap.add_argument("--profile", default="", help="运行档位（production/validation）")
    ap.add_argument("--server", default="", help="覆盖产线服务器地址")
    ap.add_argument("--no-mock-server", action="store_true",
                    help="不自动启动本机占位服务")
    ap.add_argument("--fake", action="store_true",
                    help="fake 模式：不碰硬件，强制本机占位服务")
    ap.add_argument("--mock", action="store_true",
                    help="用本机占位认证服务，但照常操作真实硬件（真机联调用）")
    ap.add_argument("--offscreen", action="store_true", help="离屏运行")
    ap.add_argument("--check", action="store_true", help="只做部署自检后退出")
    return ap.parse_args(argv)


def _sdk_report(cfg) -> bool:
    """检查测试项会用到的 SDK 实际来源（本机有两份同名包，必须核对）。"""
    print("SDK：")
    for directory in cfg.items_dirs:
        if str(directory) not in sys.path:
            sys.path.insert(0, str(directory))
    try:
        from _common import bench_hw as hw
    except Exception as exc:                     # noqa: BLE001
        print(f"  - 无法加载 items/_common：{exc}")
        return False

    paths = hw.sdk_paths()
    hw.ensure_sdk_paths()                        # 真正把钉住的目录放进 sys.path
    print("  sdk_paths：" + (", ".join(str(p) for p in paths)
                             or "（空 = 用环境里装的）"))
    ok = True
    try:
        module = importlib.import_module("litearm")
        hw.verify_origin(module, "litearm")
        print(f"  - litearm: {module.__file__}")
    except Exception as exc:                     # noqa: BLE001
        ok = False
        print(f"  - litearm: ✗ {exc}")
    try:
        configured = str(hw.section("arm").get("port") or "").strip()
        if configured:
            exists = Path(configured).exists()
            print(f"  - arm.port: {configured}"
                  f"（{'存在' if exists else '不存在，运行时自动探测'}）")
        else:
            try:
                import litearm
                found = litearm.find_cdc_port() or ""
                print(f"  - arm.port: 自动探测 → {found or '未找到'}")
                if not found:
                    ok = False
            except Exception as exc:             # noqa: BLE001
                ok = False
                print(f"  - arm.port: 自动探测失败：{exc}")
    except Exception as exc:                     # noqa: BLE001
        print(f"  - arm.port: ✗ {exc}")
    try:
        ee = hw.section("end_effector")
        mass = ee.get("mass_kg")
        if mass is None or str(mass).strip() == "":
            print("  - 末端负载：未配置（保持固件当前 payload）")
        else:
            print(f"  - 末端负载：mass_kg={mass}，com_m={ee.get('com_m')}")
    except Exception as exc:                     # noqa: BLE001
        print(f"  - 末端负载：✗ {exc}")
    return ok


def _lifecycle_report() -> bool:
    """检查运行前后置（激活 / 擦除授权）的脚本与仓库路径。"""
    try:
        from ..lifecycle import load_config as load_lifecycle, resolve_path
    except Exception as exc:                     # noqa: BLE001
        print(f"运行前后置：无法加载 lifecycle 模块：{exc}")
        return False
    data = load_lifecycle()
    lifecycle = data.get("lifecycle") if isinstance(data, dict) else None
    print("运行前后置：")
    if not isinstance(lifecycle, dict):
        print("  - 未配置（真实运行不做激活/擦除）")
        return True
    ok = True
    for key, label in (("activation", "激活"), ("erase", "擦除授权")):
        section = lifecycle.get(key)
        if not isinstance(section, dict) or not section.get("enabled", False):
            print(f"  - {label}：未启用")
            continue
        raw_script = str(section.get("script") or "").strip()
        if key == "activation" and not raw_script:
            # 进程内激活：只检查凭据来源是否就绪（不再依赖外部 checkout）。
            raw_license = str(section.get("license_file") or "").strip()
            raw_config = str(section.get("config") or "").strip()
            if raw_license:
                license_path = resolve_path(raw_license)
                exists = license_path.is_file()
                print(f"  - {label}：进程内，本地凭据 {license_path}"
                      f"（{'存在' if exists else '不存在'}）")
                ok = ok and exists
                continue
            try:
                from ..production_config import load_production_config
                if raw_config:
                    cfg_path = resolve_path(raw_config)
                    cfg = load_production_config(cfg_path)
                    print(f"  - {label}：进程内，云端配置 {cfg_path}（有效）")
                else:
                    cfg = load_production_config()
                    print(f"  - {label}：进程内，云端配置内置"
                          f"（{cfg.activation_url}）")
            except Exception as exc:             # noqa: BLE001
                print(f"  - {label}：进程内，云端配置不可用：{exc}")
                ok = False
            continue
        if key == "erase" and not raw_script:
            # 进程内 DFU：检查 pyusb/libusb 后端与 0483:df11 的访问权限。
            try:
                from .. import dfu_engine
                from ..erase import preflight_dfu_access
                backend_ok = dfu_engine.available()
                blocker = preflight_dfu_access() if backend_ok else ""
                if backend_ok and not blocker:
                    print(f"  - {label}：进程内，DFU 后端可用"
                          f"（{dfu_engine.backend_status()}）")
                else:
                    print(f"  - {label}：进程内，DFU 不可用："
                          f"{blocker or dfu_engine.backend_status()}")
                    ok = False
            except Exception as exc:             # noqa: BLE001
                print(f"  - {label}：进程内，DFU 检查失败：{exc}")
                ok = False
            continue
        script = resolve_path(raw_script)
        script_ok = bool(raw_script) and script.is_file()
        line = f"  - {label}：{script or '(未配置)'}"
        line += f"（{'存在' if script_ok else '不存在'}）"
        raw_host = str(section.get("host") or "").strip()
        host_ok = True
        if raw_host:
            host = resolve_path(raw_host)
            host_ok = host.is_dir()
            line += f"，仓库 {host}（{'存在' if host_ok else '不存在'}）"
        print(line)
        ok = ok and script_ok and host_ok
    return ok


def _writable(label: str, path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_test"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        print(f"{label}：{path}（可写）")
        return True
    except OSError as exc:
        print(f"{label}：{path}（不可写：{exc}）")
        return False


def _doctor(cfg) -> int:
    ok = True
    print(f"配置文件根目录：{cfg.root}")
    print(f"测试项目录：{', '.join(str(p) for p in cfg.items_dirs)}")
    for path in cfg.items_dirs:
        if not path.exists():
            print(f"  - 目录不存在：{path}")
    try:
        from .run_client import list_items
        data = list_items(cfg.items_dirs)
        items = list(data.get("items") or [])
        allow = list(getattr(cfg, "items_allow", []) or [])
        disabled_patterns = list(getattr(cfg, "disabled_items", []) or [])

        def _disabled(item_id: str) -> bool:
            return any(fnmatch.fnmatch(str(item_id), p)
                       for p in disabled_patterns)

        allowed = [item for item in items
                   if not allow or any(fnmatch.fnmatch(str(item.get("id")), p)
                                       for p in allow)]
        active = [item for item in allowed
                  if not _disabled(str(item.get("id")))]
        print(f"发现测试项：{len(items)}；本工位启用：{len(active)}；"
              f"未启用：{len(items) - len(active)}")
        if allow:
            print("启用的 id：" + ", ".join(str(i.get("id")) for i in active))
        for err in data.get("errors") or []:
            ok = False
            print(f"  - 清单错误：{err.get('path')}：{err.get('error')}")
    except Exception as exc:                     # noqa: BLE001
        ok = False
        print(f"  - 测试项发现失败：{exc}")
    ok = _sdk_report(cfg) and ok
    ok = _lifecycle_report() and ok
    ok = _writable("日志目录", cfg.logs_dir) and ok
    ok = _writable("上传队列", cfg.outbox_dir) and ok
    print(f"服务端：{cfg.server_base_url}")
    return 0 if ok else 1


def main(argv=None) -> int:
    args = _parse_args(argv)
    if args.offscreen:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if sys.stdout is None:
        sys.stdout = io.StringIO()
    if sys.stderr is None:
        sys.stderr = io.StringIO()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                        # noqa: BLE001
            pass

    cfg = load_config(args.config or None, profile=args.profile or None)
    if args.server:
        cfg.server_base_url = args.server.rstrip("/")
    if args.fake:
        cfg.fake = True
        use_local_mock(cfg)
    elif args.mock:
        use_local_mock(cfg)
    if args.no_mock_server:
        cfg.mock_autostart = False

    if args.check:
        return _doctor(cfg)

    mock = None
    if cfg.mock_autostart:
        mock = _start_mock(cfg)
        if mock is not None:
            # 用实际绑定端口（固定端口被占时会换临时端口）。
            cfg.server_base_url = mock.url

    uploader = None
    try:
        from PyQt5.QtCore import Qt
        from PyQt5.QtGui import QFont
        from PyQt5.QtWidgets import QApplication

        QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
        QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
        app = QApplication(sys.argv)
        app.setApplicationName("nexform-bench")
        app.setStyle("Fusion")
        app.setFont(QFont("Noto Sans CJK SC", 10))
        # 登录框是此时唯一的窗口：accept() 关闭它会触发 lastWindowClosed，
        # 若此时 quitOnLastWindowClosed 为 True，事件循环会在主窗口 show()
        # 之后立刻退出（表现为登录成功但进程 EXIT=0、界面不出现）。
        # 先关掉这个自动退出，等主窗口 show() 后再恢复。
        app.setQuitOnLastWindowClosed(False)

        from ..server.client import ServerClient
        from ..server.outbox import Outbox
        from ..server.uploader import OutboxUploader
        from .i18n import install_qt_zh
        from .login_dialog import LoginDialog
        from .main_window import MainWindow

        install_qt_zh(app)

        client = ServerClient(cfg.server_base_url, cfg.server_timeout_s)
        login = LoginDialog(client, cfg)
        if login.exec_() != LoginDialog.Accepted or login.session is None:
            return 0

        outbox = Outbox(cfg.outbox_dir)
        uploader = OutboxUploader(client, outbox, cfg, login.session.token)
        uploader.start()

        window = MainWindow(cfg, login.session, client,
                            uploader=uploader, outbox=outbox,
                            fake=cfg.fake)
        window.show()
        app.setQuitOnLastWindowClosed(True)
        return app.exec_()
    finally:
        if uploader is not None:
            uploader.request_stop()
            uploader.wait(3000)
        if mock is not None:
            mock.stop()


if __name__ == "__main__":
    raise SystemExit(main())
