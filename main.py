"""坦克动荡 Tank Turbulence —— 组合根 + 主循环。

运行：
  python main.py            # 图形界面（Pygame）
  python main.py --demo     # 图形界面 + 自动演示（录制 2 分钟备份视频用）
  python main.py --cli      # 终端版（零第三方依赖，路演兜底）
"""
from __future__ import annotations

import os
import random
import sys

# Windows 高 DPI：必须在创建窗口前调用，避免 pygame 画面被系统位图拉伸（发糊）
if sys.platform == "win32":
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

# 允许从任意目录执行：把项目根加入 sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from application.use_cases import UseCases
from domain.algorithms.m1_stream import EventStreamService
from domain.algorithms.m2_retrieval import RetrievalService
from domain.algorithms.m3_decision import DecisionService
from domain.algorithms.m4_pathfinding import PathfindingService
from domain.algorithms.m5_command import CommandService
from domain.world import World
from infrastructure.clock import SystemClock
from infrastructure.event_bus import InMemoryEventBus
from presentation.cli_renderer import CLIRenderer
from presentation.cli_view import render_map


class App:
    """组合根：唯一负责装配各层的地方。默认每次启动随机地图（可传 seed 复现）。"""

    def __init__(self, seed: int | None = None):
        if seed is None:
            seed = random.SystemRandom().randrange(1, 1_000_000)
        self.bus = InMemoryEventBus()
        self.clock = SystemClock()
        self.world = World(seed=seed, bus=self.bus, clock=self.clock)
        self.stream = EventStreamService(self.clock, self.bus)
        self.stream.bind_to_bus(self.bus)
        self.command = CommandService(self.bus)
        self.pathfinding = PathfindingService(self.bus)
        self.decision = DecisionService(self.bus)
        self.retrieval = RetrievalService(self.bus)
        self.use_cases = UseCases(
            self.world, self.bus, self.stream, self.command,
            self.pathfinding, self.decision, self.retrieval, self.clock)
        self.renderer = CLIRenderer(self.bus, self)

    # 便于测试 / 脚本调用的门面
    def execute(self, raw: str) -> list[str]:
        return self.use_cases.execute(raw)

    def recorder_types(self) -> list[str]:
        return self.bus.types()


def banner() -> None:
    print("=" * 72)
    print("  坦克动荡 Tank Turbulence · 算法设计及应用期末项目")
    print("  1 玩家 vs 2 AI · 一击必杀淘汰制 · 子弹镜面反弹可自伤 · AI 安全开火 + 躲弹")
    print("  5 模块：M4 寻路 / M3 决策(行为树+背包DP) / M2 检索 / M5 指令 / M1 事件流")
    print("  help 查看命令；plan compare / ai think / bag optimize / threat topk / demo")
    print("  空回车 = 推进 0.2 秒；quit 退出")
    print("=" * 72)


def scenario_intro(app: App) -> None:
    app.use_cases.start_match()
    print(render_map(app.world))


def _quick_bench() -> str:
    try:
        from benchmarks.run_benchmarks import quick_report
        return quick_report()
    except Exception as exc:  # 兜底：绝不因性能脚本影响现场演示
        return f"[BENCH] 运行 python benchmarks/run_benchmarks.py 生成完整对比表（{exc}）"


def cli_main() -> None:
    app = App()
    banner()
    scenario_intro(app)
    print("[READY] 1 秒启动完成。\n")
    while True:
        try:
            raw = input("tank> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nbye")
            break
        if not raw:
            app.use_cases.tick_seconds(0.2)
            continue
        if raw in ("quit", "exit"):
            print("bye")
            break
        results = app.execute(raw)
        for line in results:
            if line == "MAP_RENDER":
                print(render_map(app.world))
            elif line == "BENCH_ALL":
                print(_quick_bench())
            elif line == "bye":
                print("bye")
                return
            elif line:
                print(line)
        # 每条命令后推进一小段模拟时间，让 AI / 子弹 / 复活真正跑起来
        head = raw.split()[0].lower()
        if head in ("help", "comp"):
            dt = 0.0
        elif head in ("fire", "fp", "firepoint", "navigate", "ai", "demo") or "fire" in raw:
            dt = 0.65
        else:
            dt = 0.25
        if dt > 0:
            app.use_cases.tick_seconds(dt)
        print()


def main() -> None:
    if "--cli" in sys.argv:
        cli_main()
        return
    app = App()
    from presentation.pygame_view import PygameView
    # 正常启动先显示开始页（单人/双人模式选择）；--demo 直接进入单人自动演示
    view = PygameView(app, auto_demo=("--demo" in sys.argv))
    view.run()


if __name__ == "__main__":
    main()
