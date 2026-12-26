"""M4 寻路引擎：BFS / Dijkstra / A* 统一接口 + 真实性能对比。"""
from __future__ import annotations

import heapq
import math
import time
from collections import deque
from typing import Protocol

from ..arena import TANK_CLEARANCE
from ..events import DomainEvent, EventBusPort, Ev
from ..model import BattleMap, Coord, PathOptions, PathResult


class PathfinderPort(Protocol):
    name: str

    def find(self, world_map, start: Coord, goal: Coord,
             opts: PathOptions | None = None) -> PathResult: ...


def _neighbors(world_map, p: Coord) -> list[Coord]:
    """优先使用图预计算的邻接表（FineGraph），否则 4 邻域 can_move。"""
    nb_fn = getattr(world_map, "neighbors", None)
    if nb_fn is not None:
        return list(nb_fn(p))
    x, y = p
    out = []
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        c = (x + dx, y + dy)
        if world_map.can_move((x, y), c):
            out.append(c)
    return out


def _avoid_penalty(p: Coord, opts: PathOptions | None) -> int:
    """--avoid / 撤退选项：靠近敌人格的节点增加通行代价（不改变可达性）。"""
    if not opts or not opts.avoid_enemies or not opts.avoid_points:
        return 0
    r = opts.avoid_radius
    for ap in opts.avoid_points:
        if abs(p[0] - ap[0]) + abs(p[1] - ap[1]) <= r:
            return 3
    return 0


def _reconstruct(parent: dict[Coord, Coord], start: Coord, goal: Coord) -> list[Coord]:
    path = [goal]
    while path[-1] != start:
        path.append(parent[path[-1]])
    path.reverse()
    return path


class BfsStrategy:
    name = "bfs"

    def find(self, world_map, start, goal, opts=None):
        t0 = time.perf_counter()
        res = PathResult(algorithm=self.name, found=False)
        if not world_map.is_walkable(start) or not world_map.is_walkable(goal):
            res.elapsed_ms = (time.perf_counter() - t0) * 1000
            return res
        q = deque([start])
        parent: dict[Coord, Coord] = {}
        visited = {start}
        while q:
            cur = q.popleft()
            res.visited_order.append(cur)
            res.expanded += 1
            if cur == goal:
                res.found = True
                res.path = _reconstruct(parent, start, goal)
                # BFS 无视地形权重，但这里按真实地形累计代价，方便与 Dijkstra/A* 对比
                res.cost = float(sum(world_map.cost(n) or 1 for n in res.path[1:]))
                break
            for nb in _neighbors(world_map, cur):
                if nb not in visited:
                    visited.add(nb)
                    parent[nb] = cur
                    q.append(nb)
        res.elapsed_ms = (time.perf_counter() - t0) * 1000
        return res


class DijkstraStrategy:
    name = "dijkstra"

    def find(self, world_map, start, goal, opts=None):
        t0 = time.perf_counter()
        res = PathResult(algorithm=self.name, found=False)
        if not world_map.is_walkable(start) or not world_map.is_walkable(goal):
            res.elapsed_ms = (time.perf_counter() - t0) * 1000
            return res
        heap: list[tuple[float, int, Coord]] = [(0.0, 0, start)]
        dist = {start: 0.0}
        parent: dict[Coord, Coord] = {}
        closed: set[Coord] = set()
        counter = 0
        while heap:
            d, _, cur = heapq.heappop(heap)
            if cur in closed:
                continue
            closed.add(cur)
            res.visited_order.append(cur)
            res.expanded += 1
            if cur == goal:
                res.found = True
                res.path = _reconstruct(parent, start, goal)
                res.cost = d
                break
            for nb in _neighbors(world_map, cur):
                if nb in closed:
                    continue
                step = (world_map.cost(nb) or 1) + _avoid_penalty(nb, opts)
                nd = d + step
                if nd < dist.get(nb, float("inf")):
                    dist[nb] = nd
                    parent[nb] = cur
                    counter += 1
                    heapq.heappush(heap, (nd, counter, nb))
        res.elapsed_ms = (time.perf_counter() - t0) * 1000
        return res


class AStarStrategy:
    name = "astar"

    def find(self, world_map, start, goal, opts=None):
        t0 = time.perf_counter()
        res = PathResult(algorithm=self.name, found=False)
        if not world_map.is_walkable(start) or not world_map.is_walkable(goal):
            res.elapsed_ms = (time.perf_counter() - t0) * 1000
            return res
        min_cost = getattr(world_map, "min_cost", 1) or 1

        def h(c: Coord) -> float:
            # 曼哈顿距离 × 最小单步代价，保证可采纳（不会高估剩余代价）
            return (abs(c[0] - goal[0]) + abs(c[1] - goal[1])) * min_cost

        counter = 0
        # 堆键 (f, h, counter, node)：f 相同时优先靠近目标的节点，大幅减少开阔区扩展
        heap: list[tuple[float, float, int, Coord]] = [(h(start), h(start), 0, start)]
        g_score = {start: 0.0}
        parent: dict[Coord, Coord] = {}
        closed: set[Coord] = set()
        while heap:
            _, _, _, cur = heapq.heappop(heap)
            if cur in closed:
                continue
            closed.add(cur)
            g = g_score[cur]
            res.visited_order.append(cur)
            res.expanded += 1
            if cur == goal:
                res.found = True
                res.path = _reconstruct(parent, start, goal)
                res.cost = g
                break
            for nb in _neighbors(world_map, cur):
                if nb in closed:
                    continue
                step = (world_map.cost(nb) or 1) + _avoid_penalty(nb, opts)
                ng = g + step
                if ng < g_score.get(nb, float("inf")):
                    g_score[nb] = ng
                    parent[nb] = cur
                    counter += 1
                    hb = h(nb)
                    heapq.heappush(heap, (ng + hb, hb, counter, nb))
        res.elapsed_ms = (time.perf_counter() - t0) * 1000
        return res


class PathfindingService:
    """统一入口 + 对比入口；通过事件上报结果，不直接依赖表现层。"""

    def __init__(self, bus: EventBusPort | None = None):
        self.bus = bus
        self.strategies: dict[str, PathfinderPort] = {
            s.name: s for s in (BfsStrategy(), DijkstraStrategy(), AStarStrategy())
        }

    def plan_points(self, algo: str, graph, start_px: tuple[float, float],
                    goal_px: tuple[float, float], source: str = "command",
                    owner: str = "") -> PathResult:
        """精细坐标寻路：节点是像素点；目标自动夹回场内，输出平滑后的像素路径。"""
        strategy = self.strategies.get(algo)
        if strategy is None:
            raise ValueError(f"unknown algorithm: {algo}")
        start_px = graph.clamp_point(start_px)
        goal_px = graph.clamp_point(goal_px)
        sg, gg = graph.point_to_grid(start_px), graph.point_to_grid(goal_px)
        if not graph.is_walkable(sg):
            sg = self._nearest_walkable_visible(graph, start_px, sg)
        if not graph.is_walkable(gg):
            gg = self._nearest_walkable(graph, gg)
        res = strategy.find(graph, sg, gg)
        grid_pts = [graph.grid_to_point(g) for g in res.path] if res.found else []
        if len(grid_pts) <= 1:
            pts: list[tuple[float, float]] = []      # 起终点同一子格：无需移动
        else:
            # 用坦克真实位置作为路径起点（而不是格子角点），避免起步先朝身后小角点抖一下
            cl = getattr(graph, "clearance", TANK_CLEARANCE)
            arena = getattr(graph, "arena", None)
            if arena is not None and arena.line_clear(
                    start_px[0], start_px[1], grid_pts[1][0], grid_pts[1][1], cl):
                pts = [start_px] + grid_pts[1:]
            else:
                pts = grid_pts
        res.path = self._smooth(graph, pts) if pts else []
        res.visited_order = []          # 精细图扩展点太多，不向 UI 推送扩散动画
        res.points = list(res.path)
        if self.bus:
            self.bus.publish(DomainEvent(
                Ev.PATH_COMPUTED, owner or "pathfinder",
                {"result": res, "start": start_px, "goal": goal_px,
                 "source": source, "owner": owner}))
        return res

    @staticmethod
    def _nearest_walkable_visible(graph, point: tuple[float, float], g,
                                  radius: int = 8):
        """在半径内找离真实位置最近、且直线可达（不跨墙）的可通行子格。"""
        cx, cy = point
        cl = getattr(graph, "clearance", TANK_CLEARANCE)
        best, best_d = None, float("inf")
        for r in range(0, radius + 1):
            for dx in range(-r, r + 1):
                for dy in range(-r, r + 1):
                    if max(abs(dx), abs(dy)) != r:
                        continue
                    cand = (g[0] + dx, g[1] + dy)
                    if not graph.is_walkable(cand):
                        continue
                    px, py = graph.grid_to_point(cand)
                    d = math.hypot(px - cx, py - cy)
                    if d < best_d and graph.arena.line_clear(cx, cy, px, py, cl):
                        best, best_d = cand, d
        return best if best else PathfindingService._nearest_walkable(graph, g)

    @staticmethod
    def _nearest_walkable(graph, g, radius: int = 8):
        """目标不可走时，螺旋搜索最近的可走子格。"""
        if graph.is_walkable(g):
            return g
        for r in range(1, radius + 1):
            for dx in range(-r, r + 1):
                for dy in range(-r, r + 1):
                    cand = (g[0] + dx, g[1] + dy)
                    if graph.is_walkable(cand):
                        return cand
        return g

    @staticmethod
    def _smooth(graph, pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
        """路径平滑：在保持不碰墙的前提下尽量直视远点跳转，减少折线点数。"""
        if len(pts) <= 2:
            return pts
        arena = getattr(graph, "arena", None)
        if arena is None:
            return pts
        cl = getattr(graph, "clearance", TANK_CLEARANCE) + 1.0
        out = [pts[0]]
        i, n = 0, len(pts)
        while i < n - 1:
            j = i + 1
            while j + 1 < n and arena.line_clear(
                    pts[i][0], pts[i][1], pts[j + 1][0], pts[j + 1][1], cl):
                j += 1
            out.append(pts[j])
            i = j
        return out

    def plan(self, algo: str, world_map: BattleMap, start: Coord, goal: Coord,
             opts: PathOptions | None = None, source: str = "command") -> PathResult:
        strategy = self.strategies.get(algo)
        if strategy is None:
            raise ValueError(f"unknown algorithm: {algo}")
        res = strategy.find(world_map, start, goal, opts)
        if self.bus:
            self.bus.publish(DomainEvent(
                Ev.PATH_COMPUTED, "pathfinder",
                {"result": res, "start": start, "goal": goal,
                 "source": source, "owner": ""}))
        return res

    def compare(self, world_map: BattleMap, start: Coord, goal: Coord,
                rounds: int = 50, emit: bool = True) -> list[PathResult]:
        results: list[PathResult] = []
        for name in ("bfs", "dijkstra", "astar"):
            strategy = self.strategies[name]
            best = strategy.find(world_map, start, goal)
            total_ms = best.elapsed_ms
            for _ in range(rounds - 1):
                r = strategy.find(world_map, start, goal)
                total_ms += r.elapsed_ms
            best.elapsed_ms = total_ms / rounds
            results.append(best)
        if emit and self.bus:
            self.bus.publish(DomainEvent(
                Ev.ALGO_COMPARED, "pathfinder",
                {"results": results, "start": start, "goal": goal}))
        return results
