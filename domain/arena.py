"""竞技场几何：参考 TankTrouble 的「线段墙迷宫 + 连续坐标」模型。

- 迷宫用随机 DFS 生成完美迷宫，墙是格与格之间的线段（segment）。
- 子弹 / 坦克在连续坐标系运动，碰墙做镜面反射，命中用圆-矩形 / 圆-线段检测。
- 预计算：格间可通行边、单元格邻墙索引、精细寻路图邻接表，避免每帧全量扫描所有墙。
纯标准库，无渲染依赖。
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass

from .model import Coord

# 竞技场尺寸（格数）与像素常量
COLS, ROWS = 13, 9
CELL = 72.0                     # 每格像素边长
ARENA_W, ARENA_H = COLS * CELL, ROWS * CELL
WALL_W = 5.0                    # 墙线宽（像素）
TANK_W, TANK_H = 24.0, 32.0     # 坦克车身（长边沿行驶方向）
SHELL_R = 3.5                   # 子弹半径
BORDER_ID = -1                  # 外墙 ID
# 坦克车身碰撞半径：寻路图与行驶碰撞共用，避免 A* 放行但车身卡墙
TANK_CLEARANCE = TANK_W / 2 + WALL_W / 2
# 炮口/炮管碰撞体积：从坦克中心沿车头方向的胶囊体（圆头半径 = 炮管半宽）
BARREL_LEN = 21.0               # 炮口中心到坦克中心的距离（像素）
BARREL_W = 7.0                  # 炮管绘制宽度（像素）
BARREL_R = BARREL_W / 2.0       # 炮管碰撞半径
BARREL_CLEARANCE = WALL_W / 2 + BARREL_R   # 炮口中心线距墙中心线最小距离


@dataclass(frozen=True)
class Segment:
    """一条墙线段（水平或垂直）。"""
    sid: int
    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def horizontal(self) -> bool:
        return abs(self.y1 - self.y2) < 1e-9


class Arena:
    def __init__(self, seed: int = 2026):
        self.seed = seed
        self.segments: list[Segment] = []
        self._open_edges: set[tuple[Coord, Coord]] = set()
        self._cell_segments: dict[Coord, list[Segment]] = {}
        self._generate()
        self._build_index()

    # ---- 随机迷宫/房间生成（每次 seed 不同 → 地图结构不同）----
    def _generate(self) -> None:
        """生成保证全图连通的多样化地图：

        1. 生成树二选一：DFS 递归回溯（长走廊）或随机 Prim（多分叉）；
        2. 地形风格随机：braid 环路 / 2×2~2×3 小房间 / 3×2 中央广场；
        3. 随机打通部分剩余内墙形成环路（避免每张都是唯一通路的完美迷宫）；
        4. 由「无墙」反推「有墙」线段（参考 getBlockPositions）。
        """
        rng = random.Random(self.seed)
        n = COLS * ROWS
        opened = [[False] * n for _ in range(n)]
        dirs = ((0, -1), (-1, 0), (0, 1), (1, 0))

        def idx(c: Coord) -> int:
            return c[1] * COLS + c[0]

        def carve(a: Coord, b: Coord) -> None:
            ia, ib = idx(a), idx(b)
            if opened[ia][ib]:
                return
            opened[ia][ib] = opened[ib][ia] = True
            self._open_edges.add((a, b))
            self._open_edges.add((b, a))

        # 1) 生成树：长走廊 DFS / 多分叉 Prim 随机切换
        start = (rng.randrange(COLS), rng.randrange(ROWS))
        if rng.random() < 0.5:
            stack = [start]
            visited = {start}
            while stack:
                x, y = stack[-1]
                nbs = [(x + dx, y + dy) for dx, dy in dirs
                       if 0 <= x + dx < COLS and 0 <= y + dy < ROWS
                       and (x + dx, y + dy) not in visited]
                if not nbs:
                    stack.pop()
                    continue
                nb = rng.choice(nbs)
                carve((x, y), nb)
                visited.add(nb)
                stack.append(nb)
        else:
            visited = {start}
            frontier: list[tuple[Coord, Coord]] = []

            def add_frontier(c: Coord) -> None:
                x, y = c
                for dx, dy in dirs:
                    nx, ny = x + dx, y + dy
                    if 0 <= nx < COLS and 0 <= ny < ROWS and (nx, ny) not in visited:
                        frontier.append((c, (nx, ny)))

            add_frontier(start)
            while frontier:
                k = rng.randrange(len(frontier))
                a, b = frontier.pop(k)
                if b in visited:
                    continue
                carve(a, b)
                visited.add(b)
                add_frontier(b)

        # 2) 打开整块小房间 / 广场 / 环路
        def open_block(x0: int, y0: int, w: int, h: int) -> None:
            for yy in range(y0, y0 + h):
                for xx in range(x0, x0 + w - 1):
                    carve((xx, yy), (xx + 1, yy))
            for yy in range(y0, y0 + h - 1):
                for xx in range(x0, x0 + w):
                    carve((xx, yy), (xx, yy + 1))

        variant = rng.choices(("braid", "rooms", "plaza"), weights=(4, 3, 2))[0]
        if variant == "rooms":
            for _ in range(rng.randint(1, 2)):
                rw = rng.choice((2, 2, 3))
                rh = rng.choice((2, 2))
                open_block(rng.randint(0, COLS - rw), rng.randint(0, ROWS - rh), rw, rh)
            extra_rate = 0.06
        elif variant == "plaza":
            rw, rh = (3, 2) if rng.random() < 0.5 else (2, 3)
            open_block(rng.randint(0, COLS - rw), rng.randint(0, ROWS - rh), rw, rh)
            extra_rate = 0.07
        else:
            extra_rate = 0.16

        # 3) 打通部分剩余内墙 → 环路与多路径
        internal: list[tuple[Coord, Coord]] = []
        for y in range(ROWS):
            for x in range(COLS - 1):
                if not opened[idx((x, y))][idx((x + 1, y))]:
                    internal.append(((x, y), (x + 1, y)))
        for x in range(COLS):
            for y in range(ROWS - 1):
                if not opened[idx((x, y))][idx((x, y + 1))]:
                    internal.append(((x, y), (x, y + 1)))
        rng.shuffle(internal)
        extra = min(int(len(internal) * extra_rate), max(0, len(internal) - 30))
        for a, b in internal[:extra]:
            carve(a, b)

        # 4) 由「无墙」反推「有墙」线段
        sid = 0
        for y in range(ROWS):
            for x in range(COLS - 1):
                if not opened[idx((x, y))][idx((x + 1, y))]:
                    wx = (x + 1) * CELL
                    self.segments.append(Segment(sid, wx, y * CELL,
                                                 wx, (y + 1) * CELL))
                    sid += 1
        for x in range(COLS):
            for y in range(ROWS - 1):
                if not opened[idx((x, y))][idx((x, y + 1))]:
                    wy = (y + 1) * CELL
                    self.segments.append(Segment(sid, x * CELL, wy,
                                                 (x + 1) * CELL, wy))
                    sid += 1

    def _build_index(self) -> None:
        """把线段登记到相邻格子，运行期只检查附近几条墙而非全部 ~100 条。

        注意：线段端点两侧的格子也要登记（坦克/炮弹有碰撞半径，可能在相邻格
        靠近上一格墙段的端点），否则拐角处会漏检并卡进墙角。
        """
        table: dict[Coord, list[Segment]] = {}
        for seg in self.segments:
            if seg.horizontal:
                gy = int(round(seg.y1 / CELL))
                gx0 = int(round(seg.x1 / CELL))
                gx1 = max(gx0, int(round(seg.x2 / CELL)) - 1)
                for gx2 in range(gx0 - 1, gx1 + 2):
                    for gy2 in (gy - 1, gy):
                        if 0 <= gx2 < COLS and 0 <= gy2 < ROWS:
                            table.setdefault((gx2, gy2), []).append(seg)
            else:
                gx = int(round(seg.x1 / CELL))
                gy0 = int(round(seg.y1 / CELL))
                gy1 = max(gy0, int(round(seg.y2 / CELL)) - 1)
                for gx2 in (gx - 1, gx):
                    for gy2 in range(gy0 - 1, gy1 + 2):
                        if 0 <= gx2 < COLS and 0 <= gy2 < ROWS:
                            table.setdefault((gx2, gy2), []).append(seg)
        self._cell_segments = table

    def segments_near(self, px: float, py: float) -> list[Segment]:
        """返回可能与该点发生碰撞的墙线段（所在格四条边上的墙）。"""
        if px < 0 or py < 0 or px >= ARENA_W or py >= ARENA_H:
            return self.segments
        return self._cell_segments.get(self.world_to_cell(px, py), [])

    # ---- 几何工具 ----
    def passable(self, a: Coord, b: Coord) -> bool:
        """两相邻格中心之间是否没有墙线段阻挡（供 A* 使用，O(1)）。"""
        return (a, b) in self._open_edges

    @staticmethod
    def cell_center(gx: int, gy: int) -> tuple[float, float]:
        return (gx * CELL + CELL / 2, gy * CELL + CELL / 2)

    @staticmethod
    def world_to_cell(x: float, y: float) -> tuple[int, int]:
        return (int(x // CELL), int(y // CELL))

    @staticmethod
    def _flip_x(angle: float) -> float:
        """角度关于 Y 轴（竖直墙）镜像：dir.x 取反。"""
        dx, dy = math.cos(angle), math.sin(angle)
        return math.atan2(dy, -dx)

    @staticmethod
    def _flip_y(angle: float) -> float:
        """角度关于 X 轴（水平墙）镜像：dir.y 取反。"""
        dx, dy = math.cos(angle), math.sin(angle)
        return math.atan2(-dy, dx)

    @staticmethod
    def _seg_intersection(p1, p2, p3, p4):
        """两线段交点，无交点返回 None。"""
        ax, ay = p1
        bx, by = p2
        cx, cy = p3
        dx, dy = p4
        den = (bx - ax) * (dy - cy) - (by - ay) * (dx - cx)
        if abs(den) < 1e-9:
            return None
        t = ((cx - ax) * (dy - cy) - (cy - ay) * (dx - cx)) / den
        u = ((cx - ax) * (by - ay) - (cy - ay) * (bx - ax)) / den
        if 1e-4 < t <= 1.0 and 0.0 <= u <= 1.0:
            return (ax + t * (bx - ax), ay + t * (by - ay))
        return None

    @staticmethod
    def _push_off(hx: float, hy: float, center: float, horizontal: bool,
                  sign: float, margin: float) -> tuple[float, float]:
        """沿墙面法线把反弹点推到碰撞带外 margin+eps。

        按新方向推离在掠射角下法向分量很小，会留在墙的碰撞带内导致同一面墙反复弹；
        以切向交点 + 法线固定距离退让，才能保证一次反弹后真正离开该墙。
        """
        d = margin + 0.8
        if horizontal:
            return (hx, center + sign * d)
        return (center + sign * d, hy)

    @staticmethod
    def rect_rect_collision(cx1, cy1, ang1, w1, h1,
                            cx2, cy2, ang2, w2, h2) -> bool:
        """SAT 分离轴矩形碰撞（参考 util/Math.cc::checkRectRectCollision）。"""
        def axes(ang):
            c, s = math.cos(ang), math.sin(ang)
            return [(c, s), (-s, c)]
        a1, a2 = axes(ang1)
        b1, b2 = axes(ang2)
        vx, vy = cx1 - cx2, cy1 - cy2
        for u in (a1, a2, b1, b2):
            r1 = abs(w1 / 2 * (a1[0] * u[0] + a1[1] * u[1])) + \
                 abs(h1 / 2 * (a2[0] * u[0] + a2[1] * u[1]))
            r2 = abs(w2 / 2 * (b1[0] * u[0] + b1[1] * u[1])) + \
                 abs(h2 / 2 * (b2[0] * u[0] + b2[1] * u[1]))
            proj = abs(vx * u[0] + vy * u[1])
            if proj >= r1 + r2:
                return False
        return True

    def shell_fits(self, x: float, y: float, margin: float) -> bool:
        """导弹中心是否不与任何墙段/边界的碰撞带相交。"""
        if x < margin or x > ARENA_W - margin or y < margin or y > ARENA_H - margin:
            return False
        for seg in self.segments_near(x, y):
            if self.point_to_seg_dist(x, y, seg) < margin:
                return False
        return True

    def line_clear(self, x1: float, y1: float, x2: float, y2: float,
                   clearance: float) -> bool:
        """两点连线是否不碰墙（沿途采样，用于 aim / 路径平滑）。"""
        dx, dy = x2 - x1, y2 - y1
        dist = math.hypot(dx, dy)
        if dist < 1e-6:
            return True
        steps = max(1, int(dist / 6))
        for i in range(steps + 1):
            px = x1 + dx * i / steps
            py = y1 + dy * i / steps
            if px < clearance or px > ARENA_W - clearance or \
               py < clearance or py > ARENA_H - clearance:
                return False
            for seg in self.segments_near(px, py):
                if self.point_to_seg_dist(px, py, seg) < clearance:
                    return False
        return True

    def first_wall_hit(self, x: float, y: float,
                       tx: float, ty: float) -> float | None:
        """从 (x,y) 向 (tx,ty) 的线段第一次碰到墙时的参数 t∈(0,1]；无墙返回 None。

        指针在场地外时先把线段截到场地边界（边界按外墙处理）。
        """
        dx, dy = tx - x, ty - y
        length = math.hypot(dx, dy)
        if length < 1e-6:
            return None
        ex, ey = tx, ty
        clipped = False
        t_edge = 1.0
        if dx > 1e-9:
            t_edge = min(t_edge, (ARENA_W - x) / dx)
        elif dx < -1e-9:
            t_edge = min(t_edge, (0.0 - x) / dx)
        if dy > 1e-9:
            t_edge = min(t_edge, (ARENA_H - y) / dy)
        elif dy < -1e-9:
            t_edge = min(t_edge, (0.0 - y) / dy)
        if t_edge < 1.0:
            t_edge = max(0.0, t_edge)
            ex, ey = x + dx * t_edge, y + dy * t_edge
            clipped = True
        # 采样步长 < CELL/2，保证射线经过的每一格都被检查（不漏检墙段）
        sample_len = length * (t_edge if clipped else 1.0)
        steps = max(1, int(math.ceil(sample_len / (CELL / 4))))
        best_t: float | None = None
        seen: set[int] = set()
        inv_l2 = 1.0 / (length * length)
        for i in range(steps + 1):
            t = i / steps
            px, py = x + (ex - x) * t, y + (ey - y) * t
            for seg in self.segments_near(px, py):
                if seg.sid in seen:
                    continue
                seen.add(seg.sid)
                hit = self._seg_intersection((x, y), (ex, ey),
                                             (seg.x1, seg.y1), (seg.x2, seg.y2))
                if hit is not None:
                    ht = ((hit[0] - x) * dx + (hit[1] - y) * dy) * inv_l2
                    if 0.0 < ht <= 1.0 and (best_t is None or ht < best_t):
                        best_t = ht
        if best_t is not None:
            return best_t
        if clipped:
            return t_edge
        return None

    def tank_fits(self, x: float, y: float, heading: float) -> bool:
        """车身 + 炮口（炮管胶囊）整体是否不碰墙。

        车身沿用圆形安全半径 TANK_CLEARANCE；炮口是沿 heading 从中心伸出的
        胶囊体（中心线 0..BARREL_LEN，半径 BARREL_R），沿中心线采样检测墙段与边界，
        确保炮口不能穿墙。
        """
        edge = TANK_CLEARANCE
        if x < edge or x > ARENA_W - edge or y < edge or y > ARENA_H - edge:
            return False
        for seg in self.segments_near(x, y):
            if self.point_to_seg_dist(x, y, seg) < edge:
                return False
        ux, uy = math.cos(heading), math.sin(heading)
        bm = BARREL_CLEARANCE
        steps = max(4, int(math.ceil(BARREL_LEN / 2.5)))
        for i in range(steps + 1):
            d = BARREL_LEN * i / steps
            px = x + ux * d
            py = y + uy * d
            if px < bm or px > ARENA_W - bm or py < bm or py > ARENA_H - bm:
                return False
            for seg in self.segments_near(px, py):
                if self.point_to_seg_dist(px, py, seg) < bm:
                    return False
        return True

    def tank_can_advance(self, x: float, y: float, heading: float,
                         step: float, half_len: float = 0.0,
                         facing: float | None = None) -> bool:
        """前进 step 后的位置是否可容纳车身与炮口。

        heading 为移动方向；facing 为车头/炮口朝向（缺省与移动方向相同）。
        玩家鼠标模式下车头可独立朝向指针，因此移动时需传入当前 facing。
        """
        nx = x + math.cos(heading) * step
        ny = y + math.sin(heading) * step
        return self.tank_fits(nx, ny, heading if facing is None else facing)

    def shell_hit_wall(self, x: float, y: float, angle: float,
                       step: float) -> tuple[float, float, float, int] | None:
        """检测子弹从 (x,y) 前进 step 是否撞墙，返回 (安全位置x,y, 反弹角, 墙id)。

        在所有候选碰撞面中取最早交点 t，再沿墙面法线退到碰撞带外；
        掠射角或墙角边缘反弹一次后立即离开该墙，不会在同一面墙上反复弹射。
        """
        dx, dy = math.cos(angle) * step, math.sin(angle) * step
        nx, ny = x + dx, y + dy
        margin = WALL_W / 2 + SHELL_R
        eps = 0.8
        step2 = dx * dx + dy * dy
        if step2 < 1e-12:
            return None
        if nx < margin or nx > ARENA_W - margin:
            new_angle = self._flip_x(angle)
            px = margin + eps if nx < margin else ARENA_W - margin - eps
            py = min(max(ny, margin + eps), ARENA_H - margin - eps)
            return (px, py, new_angle, BORDER_ID)
        if ny < margin or ny > ARENA_H - margin:
            new_angle = self._flip_y(angle)
            py = margin + eps if ny < margin else ARENA_H - margin - eps
            return (nx, py, new_angle, BORDER_ID)
        # 只检查起点与终点所在格的边界墙（步长较大时退回全量扫描）
        if step > CELL / 2:
            segs = self.segments
        else:
            segs = []
            for cell in (self.world_to_cell(x, y), self.world_to_cell(nx, ny)):
                for seg in self._cell_segments.get(cell, []):
                    if seg not in segs:
                        segs.append(seg)
        # best = (t, hit_x, hit_y, wall_center, sid, horizontal, normal_sign, new_angle)
        best: tuple[float, float, float, float, int, bool, float, float] | None = None
        for seg in segs:
            if seg.horizontal:
                y0 = seg.y1
                new_angle = self._flip_y(angle)
                lines = [(y0 - margin, -1.0), (y0 + margin, 1.0),
                         (y0, -1.0 if dy > 0 else 1.0)]
                for ly, sign in lines:
                    hit = self._seg_intersection((x, y), (nx, ny),
                                                 (seg.x1, ly), (seg.x2, ly))
                    if hit:
                        t = ((hit[0] - x) * dx + (hit[1] - y) * dy) / step2
                        if 1e-4 < t <= 1.0 and (best is None or t < best[0]):
                            best = (t, hit[0], hit[1], y0, seg.sid, True, sign, new_angle)
            else:
                x0 = seg.x1
                new_angle = self._flip_x(angle)
                lines = [(x0 - margin, -1.0), (x0 + margin, 1.0),
                         (x0, -1.0 if dx > 0 else 1.0)]
                for lx, sign in lines:
                    hit = self._seg_intersection((x, y), (nx, ny),
                                                 (lx, seg.y1), (lx, seg.y2))
                    if hit:
                        t = ((hit[0] - x) * dx + (hit[1] - y) * dy) / step2
                        if 1e-4 < t <= 1.0 and (best is None or t < best[0]):
                            best = (t, hit[0], hit[1], x0, seg.sid, False, sign, new_angle)
        if best is None:
            return None
        _, hx, hy, center, sid, horizontal, sign, new_angle = best
        px, py = self._push_off(hx, hy, center, horizontal, sign, margin)
        return (px, py, new_angle, sid)

    @staticmethod
    def circle_hits_tank(cx: float, cy: float, angle: float,
                         tank_x: float, tank_y: float, tank_angle: float) -> bool:
        """圆(子弹)是否与旋转矩形(坦克)相交（贴到坦克局部轴做 AABB 检测）。"""
        c, s = math.cos(tank_angle), math.sin(tank_angle)
        dx, dy = cx - tank_x, cy - tank_y
        local_x = dx * c + dy * s
        local_y = -dx * s + dy * c
        return (abs(local_x) <= TANK_W / 2 + SHELL_R
                and abs(local_y) <= TANK_H / 2 + SHELL_R)

    @staticmethod
    def circle_hits_wall(cx: float, cy: float, arena: "Arena") -> bool:
        """中心是否压到墙线上。"""
        for seg in arena.segments_near(cx, cy):
            if seg.horizontal:
                if abs(cy - seg.y1) < WALL_W and seg.x1 - 2 <= cx <= seg.x2 + 2:
                    return True
            else:
                if abs(cx - seg.x1) < WALL_W and seg.y1 - 2 <= cy <= seg.y2 + 2:
                    return True
        return False

    @staticmethod
    def point_to_seg_dist(px: float, py: float, seg: "Segment") -> float:
        """点到线段的最短距离。"""
        dx, dy = seg.x2 - seg.x1, seg.y2 - seg.y1
        l2 = dx * dx + dy * dy
        if l2 == 0:
            return math.hypot(px - seg.x1, py - seg.y1)
        t = max(0.0, min(1.0, ((px - seg.x1) * dx + (py - seg.y1) * dy) / l2))
        return math.hypot(px - (seg.x1 + t * dx), py - (seg.y1 + t * dy))


class FineGraph:
    """精细坐标寻路图：把竞技场离散成 SUB×SUB 子格，节点是像素坐标。

    提供与 BattleMap 相同的接口（is_walkable / can_move / cost / in_bounds / neighbors），
    启动时一次性预计算可通行子格与四邻接表，BFS/Dijkstra/A* 策略无需改动即可高速运行。
    """

    def __init__(self, arena: Arena, sub: int = 4, clearance: float = None):
        self.arena = arena
        self.sub = sub
        self.step = CELL / sub
        self.gw, self.gh = COLS * sub, ROWS * sub
        self.clearance = TANK_CLEARANCE if clearance is None else clearance
        self.min_cost = 1
        self._walkable: set[tuple[int, int]] = set()
        self._adj: dict[tuple[int, int], tuple[tuple[int, int], ...]] = {}
        self._build()

    def grid_to_point(self, g: tuple[int, int]) -> tuple[float, float]:
        return (g[0] * self.step + 1e-9, g[1] * self.step + 1e-9)

    def point_to_grid(self, p: tuple[float, float]) -> tuple[int, int]:
        return (int(p[0] / self.step), int(p[1] / self.step))

    def clamp_point(self, p: tuple[float, float]) -> tuple[float, float]:
        """把任意目标点夹到竞技场可行驶范围内，避免鼠标指向场外时寻路失败。"""
        m = self.clearance + 0.5
        x = min(max(p[0], m), ARENA_W - m)
        y = min(max(p[1], m), ARENA_H - m)
        return (x, y)

    def nearest_walkable_point(self, p: tuple[float, float],
                               max_radius: int = 18,
                               branch_from: tuple[float, float] | None = None
                               ) -> tuple[float, float]:
        """返回离给定点（鼠标指针位置）最近的可通行像素点。

        - 指针本身位于可走子格：直接取该子格；
        - 指针压在墙线 / 不可走子格：按切比雪夫环向外搜索，取欧氏距离最近的
          可通行子格，使坦克只走到鼠标附近最近的可走点，而不是远处目标；
        - branch_from 非空时要求候选点与 branch_from 的连线不穿过任何墙，
          避免吸附到墙另一侧的可走点（目标点不能穿墙）。
        """
        p = self.clamp_point(p)

        def visible(cx: float, cy: float) -> bool:
            if branch_from is None:
                return True
            return self.arena.first_wall_hit(branch_from[0], branch_from[1],
                                             cx, cy) is None

        g = self.point_to_grid(p)
        if self.is_walkable(g):
            gx, gy = self.grid_to_point(g)
            if visible(gx, gy):
                return (gx, gy)
        px, py = p
        best = None
        best_d = float("inf")
        for r in range(1, max_radius + 1):
            if best is not None and (r - 1) * self.step > best_d:
                break
            ring: list[tuple[int, int]] = []
            for dx in range(-r, r + 1):
                ring.append((dx, -r))
                ring.append((dx, r))
            for dy in range(-r + 1, r):
                ring.append((-r, dy))
                ring.append((r, dy))
            for dx, dy in ring:
                cand = (g[0] + dx, g[1] + dy)
                if not self.is_walkable(cand):
                    continue
                cx, cy = self.grid_to_point(cand)
                if not visible(cx, cy):
                    continue
                d = math.hypot(cx - px, cy - py)
                if d < best_d:
                    best, best_d = cand, d
        if best is None:
            if branch_from is not None:
                # 极端情况（目标点深处墙另一侧）：退回到离坦克最近的可走点
                return self.nearest_walkable_point(branch_from, max_radius, None)
            return self.grid_to_point(g)
        return self.grid_to_point(best)

    def _is_free_point(self, px: float, py: float) -> bool:
        cl = self.clearance
        if px < cl or py < cl or px > ARENA_W - cl or py > ARENA_H - cl:
            return False
        for seg in self.arena.segments_near(px, py):
            if self.arena.point_to_seg_dist(px, py, seg) < cl:
                return False
        return True

    def _build(self) -> None:
        # 1) 标记可通行子格
        for gy in range(self.gh):
            for gx in range(self.gw):
                px, py = self.grid_to_point((gx, gy))
                if self._is_free_point(px, py):
                    self._walkable.add((gx, gy))
        # 2) 预计算四邻接表：两端可走且中点不贴墙（防擦角穿墙）
        for g in self._walkable:
            px, py = self.grid_to_point(g)
            nbs = []
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nb = (g[0] + dx, g[1] + dy)
                if nb not in self._walkable:
                    continue
                bx, by = self.grid_to_point(nb)
                mx, my = (px + bx) / 2, (py + by) / 2
                if all(self.arena.point_to_seg_dist(mx, my, seg) >= self.clearance
                       for seg in self.arena.segments_near(mx, my)):
                    nbs.append(nb)
            self._adj[g] = tuple(nbs)

    # ---- BattleMap 兼容接口（节点 = 子格索引，坐标 = 像素点）----
    def in_bounds(self, g) -> bool:
        return 0 <= g[0] < self.gw and 0 <= g[1] < self.gh

    def is_walkable(self, g) -> bool:
        return tuple(g) in self._walkable

    def cost(self, g) -> int:
        return 1

    def can_move(self, a, b) -> bool:
        return tuple(b) in self._adj.get(tuple(a), ())

    def neighbors(self, g):
        return self._adj.get(tuple(g), ())
