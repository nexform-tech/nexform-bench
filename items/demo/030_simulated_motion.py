# -*- coding: utf-8 -*-
"""示例测试项：运动 + 安全回调。

真实测试项在这里换成 litearm-python / litegrip-python / 灵巧手 SDK 的调用。
要点：

- `ctx.on_safety_stop`：操作员按急停/停止时，框架在控制线程**立即**调用，
  即使测试项卡在阻塞调用里也能先让设备停下；
- `ctx.sleep`：可中断等待，停止时抛 ItemAborted，测试项放手退出；
- 收尾**不要**失能/急停，回位与收尾交给最后一支收尾测试项。
"""

ITEM = {
    "id": "demo.simulated_motion",
    "title": "自检：模拟运动 + 急停",
    "domain": "demo",
    "order": 30,
    "description": "5 秒模拟动作；期间可点停止或急停验证安全回调。",
    "timeout_s": 60,
    "criteria": {"settle_s": 0.5},
}


def run(ctx):
    stopped = {"done": False}

    def safety(reason):
        if stopped["done"]:
            return
        stopped["done"] = True
        ctx.warn(f"安全回调已执行：{reason}")

    ctx.on_safety_stop(safety)
    settle = float(ctx.criteria("settle_s", 0.5))
    ctx.info(f"模拟运动开始（settle_s={settle}）")
    for step in range(10):
        ctx.sleep(0.5)
        ctx.progress((step + 1) / 10, f"第 {step + 1}/10 步")
    ctx.info("模拟运动结束")
    return ctx.pass_("模拟动作完成", data={"steps": 10})


if __name__ == "__main__":
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    from _common.standalone import main as _standalone
    raise SystemExit(_standalone(__file__))
