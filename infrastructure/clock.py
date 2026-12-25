"""时钟实现：真实时钟与可冻结的测试时钟。"""
from __future__ import annotations

import time


class SystemClock:
    def now(self) -> float:
        return time.time()


class FakeClock:
    """测试用：可冻结时间，保证性能数据与滑动窗口可复现。"""

    def __init__(self, start: float = 0.0):
        self.t = start

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds
