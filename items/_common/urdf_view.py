# -*- coding: utf-8 -*-
"""用 MuJoCo 离屏渲染 LiteArm 七轴模型（assets/litearm7）为 PNG。

给人工确认弹窗提供「URDF 模型图」：模型严格跟随**指令角**（写 qpos 后
mj_forward，不做物理仿真），操作员拿它与真机实际姿态对照即可发现关节
装反（与 litearm-test-host 的 ``hw/sim_model.py`` 同一做法）。

只依赖 mujoco + numpy；渲染失败时调用方应降级为纯文字弹窗，不能让
「模型图渲不出来」把方向检查卡死。
"""
from __future__ import annotations

import os
import struct
import zlib
from pathlib import Path

# 必须在 import mujoco 之前指定 GL 后端（mujoco 在导入时读取该变量）。
os.environ.setdefault("MUJOCO_GL", "glfw")

import mujoco  # noqa: E402
import numpy as np  # noqa: E402

_VIEW_W, _VIEW_H = 560, 420


def _data_root() -> Path:
    try:
        from nexform_bench.paths import data_root
        return Path(data_root())
    except Exception:                            # noqa: BLE001
        return Path(__file__).resolve().parents[2]


def model_path() -> Path:
    return _data_root() / "assets" / "litearm7" / "litearm7.xml"


def _write_png(path: Path, rgb: np.ndarray) -> None:
    """把 (H, W, 3) uint8 RGB 写成 PNG（标准库，不依赖 Pillow）。"""
    rgb = np.ascontiguousarray(rgb, dtype=np.uint8)
    h, w, _ = rgb.shape
    raw = b"".join(b"\x00" + rgb[y].tobytes() for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", ihdr)
           + chunk(b"IDAT", zlib.compress(raw, 6))
           + chunk(b"IEND", b""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


class ArmRenderer:
    """LiteArm 七轴模型离屏渲染器；一个实例复用（同一线程）。"""

    def __init__(self, width: int = _VIEW_W, height: int = _VIEW_H) -> None:
        xml = model_path()
        if not xml.is_file():
            raise FileNotFoundError(f"未找到 MuJoCo 模型：{xml}")
        self.model = mujoco.MjModel.from_xml_path(str(xml))
        self.data = mujoco.MjData(self.model)
        self._renderer = mujoco.Renderer(self.model, height=height, width=width)
        self.camera = mujoco.MjvCamera()
        mujoco.mjv_defaultFreeCamera(self.model, self.camera)
        self.camera.lookat[:] = (0.0, 0.02, 0.38)
        self.camera.distance = 1.30
        self.camera.azimuth = 138.0
        self.camera.elevation = -8.0

    def render_to(self, q, path) -> Path:
        """按指令关节角 ``q`` 渲染一帧并写到 ``path``（PNG）。"""
        q = np.asarray(q, dtype=float).reshape(-1)
        n = min(len(q), int(self.model.nq))
        self.data.qpos[:] = 0.0
        self.data.qpos[:n] = q[:n]
        mujoco.mj_forward(self.model, self.data)
        self._renderer.update_scene(self.data, camera=self.camera)
        rgb = self._renderer.render()
        out = Path(path)
        _write_png(out, rgb)
        return out

    def close(self) -> None:
        if self._renderer is not None:
            try:
                self._renderer.close()
            finally:
                self._renderer = None
