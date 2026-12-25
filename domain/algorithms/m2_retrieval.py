"""M2 检索推荐：哈希表 / 自实现快速排序 / 二分查找 / Top-K（堆与排序双方案）。"""
from __future__ import annotations

import heapq
import time
from typing import Callable

from ..events import DomainEvent, EventBusPort, Ev
from ..model import Item, Tank


def threat_score(t: Tank, origin: Tank) -> float:
    """威胁评分：距离越近威胁越高（1..100），附加剩余弹药微调。"""
    d = max(1, abs(t.pos[0] - origin.pos[0]) + abs(t.pos[1] - origin.pos[1]))
    return 100.0 / d + t.ammo / 100.0


class RetrievalService:
    def __init__(self, bus: EventBusPort | None = None):
        self.bus = bus
        self._by_id: dict[str, Tank | Item] = {}

    # ---- 哈希表：O(1) 精确查询 ----
    def index(self, entities: list) -> None:
        for e in entities:
            self._by_id[self._id(e)] = e

    @staticmethod
    def _id(e) -> str:
        return getattr(e, "id", "")

    def by_id(self, entity_id: str) -> Tank | Item | None:
        return self._by_id.get(entity_id)

    def clear(self) -> None:
        self._by_id.clear()

    def all_entities(self) -> list:
        return list(self._by_id.values())

    # ---- 快速排序（三路划分 + 三数取中 + 小侧递归，防重复值退化/爆栈）----
    @staticmethod
    def quicksort(items: list, key: Callable, reverse: bool = True) -> list:
        arr = list(items)
        if len(arr) <= 1:
            return arr
        better = (lambda a, b: a > b) if reverse else (lambda a, b: a < b)

        def sort_loop(lo: int, hi: int) -> None:
            while lo < hi:
                mid = (lo + hi) // 2
                a, b, c = key(arr[lo]), key(arr[mid]), key(arr[hi])
                if better(a, b):
                    pv = b if better(b, c) else (c if better(a, c) else a)
                else:
                    pv = a if better(a, c) else (c if better(b, c) else b)
                # 三路划分：比 pivot 优 | 等于 pivot | 比 pivot 差
                lt, i, gt = lo, lo, hi
                while i <= gt:
                    kv = key(arr[i])
                    if better(kv, pv):
                        arr[lt], arr[i] = arr[i], arr[lt]
                        lt += 1
                        i += 1
                    elif kv == pv:
                        i += 1
                    else:
                        arr[i], arr[gt] = arr[gt], arr[i]
                        gt -= 1
                # 先递归较小一侧，较大一侧用循环消化，栈深度 O(log n)
                if lt - lo < hi - gt:
                    sort_loop(lo, lt - 1)
                    lo = gt + 1
                else:
                    sort_loop(gt + 1, hi)
                    hi = lt - 1

        sort_loop(0, len(arr) - 1)
        return arr

    # ---- 二分查找：在升序数组中 O(log n) 定位目标 ----
    @staticmethod
    def binary_search(sorted_values: list[float], target: float) -> int:
        lo, hi = 0, len(sorted_values) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if sorted_values[mid] == target:
                return mid
            if sorted_values[mid] < target:
                lo = mid + 1
            else:
                hi = mid - 1
        return -1

    @staticmethod
    def lower_bound(sorted_values: list[float], target: float) -> int:
        """第一个 >= target 的下标（用于排行榜分数阈值定位）。"""
        lo, hi = 0, len(sorted_values)
        while lo < hi:
            mid = (lo + hi) // 2
            if sorted_values[mid] < target:
                lo = mid + 1
            else:
                hi = mid
        return lo

    # ---- Top-K：最小堆 O(n log k) vs 排序 O(n log n) ----
    def top_k(self, candidates: list, k: int, score: Callable,
              method: str = "heap") -> list:
        if k <= 0 or not candidates:
            return []
        if method == "sort":
            return self.quicksort(candidates, score)[:k]
        heap: list[tuple[float, int, object]] = []
        for i, e in enumerate(candidates):
            s = score(e)
            if len(heap) < k:
                heapq.heappush(heap, (s, i, e))
            elif s > heap[0][0]:
                heapq.heapreplace(heap, (s, i, e))
        ordered = sorted(heap, key=lambda x: x[0], reverse=True)
        return [e for _, _, e in ordered]

    # ---- 场景：威胁 Top-K / 补给性价比推荐 / 排行榜 ----
    def rank_threats(self, origin: Tank, enemies: list[Tank], k: int = 3,
                     method: str = "heap") -> list[Tank]:
        t0 = time.perf_counter()
        result = self.top_k(enemies, k, lambda t: threat_score(t, origin), method)
        ms = (time.perf_counter() - t0) * 1000
        if self.bus:
            entries = []
            for t in result:
                dist = max(1, abs(t.pos[0] - origin.pos[0])
                           + abs(t.pos[1] - origin.pos[1]))
                entries.append({"id": t.id, "score": round(threat_score(t, origin), 3),
                                "ammo": t.ammo, "pos": t.pos, "dist": dist})
            self.bus.publish(DomainEvent(Ev.THREAT_RANKED, origin.id, {
                "entries": entries, "method": method, "ms": ms, "k": k,
            }))
        return result

    def recommend_items(self, items: list[Item], k: int = 3,
                        method: str = "heap") -> list[Item]:
        return self.top_k(items, k,
                          lambda i: i.value / max(1, i.weight), method)

    def leaderboard(self, tanks: list[Tank], origin: Tank) -> list[Tank]:
        return self.quicksort(tanks, lambda t: threat_score(t, origin))
