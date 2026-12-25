"""战场世界：线段墙迷宫（参考 TankTrouble）+ 连续坐标坦克 / 子弹 + 一击必杀。

核心规则对齐参考项目：
  - Arena 生成完美迷宫，墙是格间线段；FineGraph 为精细像素寻路图。
  - 坦克连续像素坐标，车头与炮口始终同向（angle 同步 heading）；子弹连续飞行，碰墙镜面反弹。
  - 子弹一击必杀、命中即淘汰出本局；场上只剩 ≤1 辆存活坦克时才结束本局，
    1 秒后换新地图进入下一回合，最后存活者记 1 胜场，胜场持续累计直到玩家主动退出。
  - 不误伤同队队友（单人模式三名坦克各属独立队伍，AI 之间也可互相命中）；
    刚出膛的子弹不伤发射者，反弹后的子弹可以打死发射者自己（参考 checkShellTankCollision）。
  - 提供 shot_outcome() 弹道模拟：AI 开火前检查「能否命中敌人且不会先打到自己」。
"""
from __future__ import annotations

import math
import random

from .arena import (ARENA_H, ARENA_W, BARREL_LEN, CELL, COLS, ROWS, SHELL_R,
                    TANK_CLEARANCE, TANK_H, TANK_W, WALL_W,
                    Arena, FineGraph)
from .events import DomainEvent, EventBusPort, Ev
from .model import (BULLET_SPEED, FIRE_COOLDOWN, LETHAL_DAMAGE, MAX_SHELLS,
                    RESPAWN_DELAY, BattleMap, Bullet, Coord,
                    FLOOR, Tank)

__all__ = ["World", "RESPAWN_DELAY"]


class World:
    def __init__(self, width: int = COLS, height: int = ROWS, seed: int = 2026,
                 bus: EventBusPort | None = None, clock=None):
        self.bus = bus
        self.clock = clock
        self.rng = random.Random(seed)
        self.seed = seed
        self.arena = Arena(seed)
        self.fine_graph = FineGraph(self.arena)       # 精细坐标寻路图（像素节点）
        self.map = self._grid_from_arena()            # 格子视图（算法对比 / 格子寻路用）
        self.map_version = 0
        self.tanks: dict[str, Tank] = {}
        self.bullets: list[Bullet] = []
        self.scores: dict[str, int] = {"player": 0, "enemy": 0}
        self.stats: dict[str, dict[str, int]] = {
            "shots": {"player": 0, "enemy": 0},
            "hits": {"player": 0, "enemy": 0},
            "self_kills": {"player": 0, "enemy": 0},
        }
        self.death_sites: dict[str, tuple[float, float]] = {}
        self.round_no = 1                      # 当前是第几局（本局只剩 ≤1 辆存活坦克才换图并 +1）
        self._round_reset_at: float | None = None  # 非 None 表示正在 1s 换图过渡
        self.deterministic_rounds = False      # 测试可置 True：每回合换图使用递增 seed 保证可复现
        self._elapsed = 0.0
        self._seq = 0
        self._bullet_seq = 0

    def _grid_from_arena(self) -> BattleMap:
        m = BattleMap(COLS, ROWS, [[FLOOR for _ in range(COLS)] for _ in range(ROWS)])
        m.passable = self.arena.passable
        return m

    # ---- 对局生命周期 ----
    def reset_state(self) -> None:
        """清空实体与比分，保留同一张地图，准备下一局。"""
        self.tanks.clear()
        self.bullets.clear()
        self.scores = {"player": 0, "enemy": 0}
        self.stats = {"shots": {"player": 0, "enemy": 0},
                      "hits": {"player": 0, "enemy": 0},
                      "self_kills": {"player": 0, "enemy": 0}}
        self.death_sites.clear()
        self.round_no = 1
        self._round_reset_at = None
        self._elapsed = 0.0

    def _next_seed(self) -> int:
        if self.deterministic_rounds:
            return self.seed + 1
        sr = random.SystemRandom()
        seed = sr.randrange(1, 1_000_000)
        while seed == self.seed:
            seed = sr.randrange(1, 1_000_000)
        return seed

    def _rebuild_map(self, seed: int) -> None:
        self.seed = int(seed)
        self.rng = random.Random(self.seed)
        self.arena = Arena(self.seed)
        self.fine_graph = FineGraph(self.arena)
        self.map = self._grid_from_arena()
        self.map_version += 1

    def regenerate(self, seed: int | None = None) -> int:
        """随机生成一张新地图（尺寸/规则不变，拓扑随机），清空对局状态并返回新 seed。"""
        self._rebuild_map(self._next_seed() if seed is None else seed)
        self.reset_state()
        return self.seed

    @property
    def elapsed(self) -> float:
        return self._elapsed

    @property
    def round_resetting(self) -> bool:
        return self._round_reset_at is not None

    def _start_new_round(self) -> None:
        """一次对决结束后的下一回合：换新随机地图、保留比分、双方在新图重开。"""
        self._round_reset_at = None
        self._rebuild_map(self._next_seed())
        self.bullets.clear()
        self.death_sites.clear()
        self._elapsed = 0.0
        tanks = list(self.tanks.values())
        for t in tanks:
            t.alive = False                # 先全部置空，便于新地图选位
        placed: dict[str, list[Coord]] = {}
        for t in tanks:
            opp = [p for team, ps in placed.items() if team != t.team for p in ps]
            pos = self.pick_spawn_tile(away_from=opp, min_dist=4 if opp else 0)
            x, y = self.arena.cell_center(*pos)
            t.pos = pos
            t.x, t.y = x, y
            t.heading = 0.0 if t.team == "player" else math.pi
            t.angle = t.heading
            t.move_heading = t.heading
            t.ammo = MAX_SHELLS
            t.fire_cd = 0.0
            t.respawn_in = 0.0
            t.alive = True
            placed.setdefault(t.team, []).append(pos)
        self.round_no += 1
        self._emit(Ev.ROUND_STARTED, "world", {
            "round": self.round_no, "seed": self.seed,
            "scores": dict(self.scores),
        })
        for t in tanks:
            self._emit(Ev.TANK_SPAWNED, t.id, {
                "tank": t.id, "team": t.team, "pos": t.pos,
                "human": t.human, "respawn": True,
            })

    def next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}_{self._seq}"

    # ---- 实体 ----
    def add_tank(self, team: str = "enemy", pos: Coord | None = None,
                 tank_id: str | None = None, human: bool = False) -> Tank:
        tid = tank_id or self.next_id("tank")
        if pos is None or pos in self._occupied() or not (0 <= pos[0] < COLS and 0 <= pos[1] < ROWS):
            pos = self._free_tile()
        x, y = self.arena.cell_center(*pos)
        angle = 0.0 if team == "player" else math.pi
        tank = Tank(id=tid, team=team, pos=pos, x=x, y=y,
                    angle=angle, heading=angle, move_heading=angle, human=human)
        self.tanks[tid] = tank
        self._emit(Ev.TANK_SPAWNED, tid, {"tank": tid, "pos": pos, "team": team,
                                         "human": human, "respawn": False})
        return tank

    def get(self, entity_id: str):
        return self.tanks.get(entity_id)

    def tank(self, tid: str) -> Tank | None:
        return self.tanks.get(tid)

    def tanks_of_team(self, team: str) -> list[Tank]:
        return [t for t in self.tanks.values() if t.team == team]

    def _occupied(self) -> set[Coord]:
        return {t.pos for t in self.tanks.values() if t.alive}

    def _free_tile(self) -> Coord:
        for _ in range(500):
            c = (self.rng.randrange(1, COLS - 1), self.rng.randrange(1, ROWS - 1))
            if c not in self._occupied():
                return c
        for y in range(ROWS):
            for x in range(COLS):
                if (x, y) not in self._occupied():
                    return (x, y)
        return (1, 1)

    def pick_spawn_tile(self, away_from: list[Coord] | None = None,
                        min_dist: int = 4) -> Coord:
        """选一个远离指定格子的空格（用于出生 / 复活，避免贴脸）。"""
        away_from = away_from or []
        free: list[tuple[int, Coord]] = []
        for y in range(ROWS):
            for x in range(COLS):
                c = (x, y)
                if c in self._occupied():
                    continue
                if away_from:
                    d = min(abs(x - ax) + abs(y - ay) for ax, ay in away_from)
                else:
                    d = 99
                free.append((d, c))
        if not free:
            return (1, 1)
        far = [c for d, c in free if d >= min_dist]
        if not far:
            best = max(d for d, _ in free)
            far = [c for d, c in free if d == best]
        return self.rng.choice(far)

    # ---- 炮口碰撞感知的转向 ----
    def _rotate_toward_safe(self, tank: Tank, desired: float,
                            max_turn: float) -> float:
        """朝 desired 最多转 max_turn，带炮口碰撞检测；返回实际转过的角度。"""
        if max_turn <= 0:
            return 0.0
        diff = (desired - tank.heading + math.pi) % (2 * math.pi) - math.pi
        step_ang = max(-max_turn, min(max_turn, diff))
        if abs(step_ang) < 1e-9:
            return 0.0
        if self.arena.tank_fits(tank.x, tank.y, tank.heading + step_ang):
            tank.heading += step_ang
            tank.angle = tank.heading
            return step_ang
        # 炮口会碰到墙：二分找当前允许的最大旋转角，避免炮口穿墙
        lo, hi = 0.0, step_ang
        for _ in range(8):
            mid = (lo + hi) / 2.0
            if self.arena.tank_fits(tank.x, tank.y, tank.heading + mid):
                lo = mid
            else:
                hi = mid
        if abs(lo) > 1e-4:
            tank.heading += lo
            tank.angle = tank.heading
            return lo
        return 0.0

    def rotate_toward(self, tid: str, target_angle: float, dt: float,
                      turn_rate: float = 16.0) -> bool:
        """玩家鼠标/命令朝向：带炮口碰撞地转向目标方向。"""
        tank = self.tanks.get(tid)
        if not tank or not tank.alive:
            return False
        rotated = self._rotate_toward_safe(tank, target_angle, turn_rate * dt)
        return abs(rotated) > 1e-6

    # ---- 连续驾驶（纯追踪弧线转向）----
    def drive_pursuit(self, tid: str, points: list[tuple[float, float]],
                      dt: float, speed: float = 85.0,
                      lookahead: float = 54.0,
                      turn_rate: float = 3.4,
                      free_facing: bool = False) -> int:
        """沿 A* 路径行驶。

        free_facing=False（AI）：车头 heading 跟路径方向转，炮口 angle 同步。
        free_facing=True（玩家鼠标操控）：车头/炮口朝向由外部（鼠标指针方向）控制，
        这里只用内部 move_heading 平滑转向并沿路径移动，实现“车头始终对着鼠标方向”
        同时 A* 负责绕墙。
        车头/炮口与移动都会检测炮口碰撞体积，炮口不会穿墙。
        返回已走过的路径点数量；撞墙时滑墙脱困或原地不动。
        """
        tank = self.tanks.get(tid)
        if not tank or not tank.alive or not points:
            return 0
        # 路径首点通常是坦克规划时的自身位置：先跳过，避免起步顺着旧车头方向抽动一帧
        skip = 0
        while points and math.hypot(points[0][0] - tank.x,
                                    points[0][1] - tank.y) < 6.0:
            points = points[1:]
            skip += 1
        if not points:
            return skip
        # 按路径顺序跟踪第一个未到达路点（路径已平滑，段内直线可达；不再跨点挑近处点导致打转）
        aim = points[0]
        desired = math.atan2(aim[1] - tank.y, aim[0] - tank.x)
        if free_facing:
            cur = tank.move_heading
            diff = (desired - cur + math.pi) % (2 * math.pi) - math.pi
            rate = turn_rate * (1.75 if abs(diff) > 0.9 else 1.0)
            max_turn = rate * dt
            new_dir = cur + max(-max_turn, min(max_turn, diff))
            tank.move_heading = new_dir
            # 车头/炮口保持指向鼠标，仅内部移动方向转弯
        else:
            diff = (desired - tank.heading + math.pi) % (2 * math.pi) - math.pi
            rate = turn_rate * (1.75 if abs(diff) > 0.9 else 1.0)
            self._rotate_toward_safe(tank, desired, rate * dt)
            new_dir = tank.heading
            tank.move_heading = new_dir

        speed_scale = max(0.0, 1.0 - abs(diff) / 1.9)
        if speed_scale <= 0.05:
            return skip
        step = speed * speed_scale * dt
        facing = tank.heading if free_facing else None
        if not self.arena.tank_can_advance(tank.x, tank.y, new_dir, step,
                                           facing=facing):
            # 贴墙脱困：小角度搜索可走方向（同时保证炮口/车头转向后不碰墙）
            for k in range(1, 13):
                for sgn in (1, -1):
                    cand = new_dir + sgn * k * (math.pi / 36)
                    if not free_facing and not self.arena.tank_fits(
                            tank.x, tank.y, cand):
                        continue
                    if self.arena.tank_can_advance(tank.x, tank.y, cand, step,
                                                   facing=facing):
                        if free_facing:
                            tank.move_heading = cand
                        else:
                            tank.heading = cand
                            tank.angle = cand
                            tank.move_heading = cand
                        tank.x += math.cos(cand) * step
                        tank.y += math.sin(cand) * step
                        self._sync_cell(tank)
                        return skip
            return skip
        tank.x += math.cos(new_dir) * step
        tank.y += math.sin(new_dir) * step
        self._sync_cell(tank)
        consumed = 0
        for p in points:
            if math.hypot(p[0] - tank.x, p[1] - tank.y) < 15:
                consumed += 1
            else:
                break
        return skip + consumed

    def drive_manual(self, tid: str, turn: float, throttle: float, dt: float,
                     speed: float = 85.0, turn_rate: float = 3.2) -> bool:
        """双人模式 P2：坦克式驾驶（A/D 原地转向，W/S 沿车头前进/后退）。

        turn<0 逆时针（A）、turn>0 顺时针（D）；throttle>0 前进（W）、
        throttle<0 后退（S）。车头与炮口始终同向（angle=heading），
        移动不改变车头朝向；转向与移动都受炮口碰撞体积约束，炮口不能穿墙。
        返回本帧是否发生了转向或移动。
        """
        tank = self.tanks.get(tid)
        if not tank or not tank.alive or self._round_reset_at is not None:
            return False
        if dt <= 0:
            return False
        moved = False
        # 1) 原地旋转：屏幕坐标 y 向下，heading 减小=逆时针，增大=顺时针
        if abs(turn) > 1e-6:
            step_turn = max(-1.0, min(1.0, turn)) * turn_rate * dt
            desired = tank.heading + step_turn
            rotated = self._rotate_toward_safe(tank, desired, turn_rate * dt)
            moved = moved or abs(rotated) > 1e-6
        # 2) 沿车头前进/后退：车头/炮口不随行进方向翻转
        tank.move_heading = tank.heading
        if abs(throttle) > 1e-6:
            move_dir = tank.heading if throttle > 0 else tank.heading + math.pi
            step = speed * min(1.0, abs(throttle)) * dt
            if self.arena.tank_can_advance(tank.x, tank.y, move_dir, step,
                                           facing=tank.heading):
                tank.x += math.cos(move_dir) * step
                tank.y += math.sin(move_dir) * step
                self._sync_cell(tank)
                moved = True
        return moved

    def _sync_cell(self, tank: Tank) -> None:
        old = tank.pos
        tank.pos = self.arena.world_to_cell(tank.x, tank.y)
        if tank.pos != old:
            self._emit(Ev.TANK_MOVED, tank.id, {"from": old, "to": tank.pos})

    def move_tank(self, tid: str, c: Coord) -> bool:
        """CLI / 测试用：把坦克瞬移到目标格中心（需直线不穿墙）。"""
        tank = self.tanks.get(tid)
        if not tank or not tank.alive or not (0 <= c[0] < COLS and 0 <= c[1] < ROWS):
            return False
        tx, ty = self.arena.cell_center(*c)
        dx, dy = tx - tank.x, ty - tank.y
        dist = math.hypot(dx, dy)
        if dist < 1e-6:
            return True
        ux, uy = dx / dist, dy / dist
        hit = self.arena.shell_hit_wall(tank.x, tank.y,
                                        math.atan2(uy, ux), dist)
        if hit:
            return False
        tank.x, tank.y = tx, ty
        tank.heading = math.atan2(uy, ux)
        tank.angle = tank.heading
        tank.move_heading = tank.heading
        self._sync_cell(tank)
        return True

    # ---- 开火 ----
    def can_fire(self, tid: str) -> tuple[bool, str]:
        tank = self.tanks.get(tid)
        if not tank:
            return False, "no tank"
        if not tank.alive:
            return False, "dead"
        if self._round_reset_at is not None:
            return False, "round reset"
        if tank.ammo <= 0:
            return False, "no ammo"
        if tank.fire_cd > 0:
            return False, "cooldown"
        return True, ""

    def fire(self, tid: str, target_id: str, cooldown: float | None = None) -> bool:
        """命令 / 测试用开火：车头转向目标后沿车头（炮口）方向发射。"""
        shooter, target = self.tanks.get(tid), self.tanks.get(target_id)
        if not shooter or not target or not target.alive:
            return False
        ang = math.atan2(target.y - shooter.y, target.x - shooter.x)
        shooter.heading = ang
        shooter.angle = ang                      # 炮口与车头始终同向
        shooter.move_heading = ang
        return self._spawn_bullet(shooter, ang, cooldown=cooldown, target_label=target_id)

    def fire_toward(self, tid: str, point: tuple[float, float],
                    cooldown: float | None = None) -> bool:
        """玩家点击开火：车头与炮口先一起对准指针方向，再沿该方向出膛。"""
        shooter = self.tanks.get(tid)
        if not shooter:
            return False
        ang = math.atan2(point[1] - shooter.y, point[0] - shooter.x)
        shooter.heading = ang
        shooter.angle = ang                      # 车头=炮口，且都指向指针方向
        shooter.move_heading = ang
        return self._spawn_bullet(shooter, ang, cooldown=cooldown, target_label="pointer")

    def fire_along(self, tid: str, angle: float,
                   cooldown: float | None = None) -> bool:
        """沿车头/炮口方向开火（AI 车头对准且弹道安全后开火）。"""
        shooter = self.tanks.get(tid)
        if not shooter:
            return False
        return self._spawn_bullet(shooter, angle, cooldown=cooldown, target_label="forward")

    def _spawn_bullet(self, shooter: Tank, angle: float,
                      cooldown: float | None = None,
                      target_label: str = "") -> bool:
        ok, _ = self.can_fire(shooter.id)
        if not ok:
            return False
        shooter.ammo = max(0, shooter.ammo - 1)
        shooter.fire_cd = FIRE_COOLDOWN if cooldown is None else cooldown
        self._bullet_seq += 1
        ux, uy = math.cos(angle), math.sin(angle)
        px = shooter.x + ux * BARREL_LEN
        py = shooter.y + uy * BARREL_LEN
        bullet = Bullet(
            id=f"b{self._bullet_seq}", pos=(px, py), direction=(ux, uy),
            owner_id=shooter.id, owner_team=shooter.team,
            damage=LETHAL_DAMAGE, ttl=10, speed=BULLET_SPEED, bounces=0,
        )
        self.bullets.append(bullet)
        self.stats["shots"][shooter.team] = self.stats["shots"].get(shooter.team, 0) + 1
        self._emit(Ev.TANK_FIRED, shooter.id, {
            "target": target_label, "angle": angle, "ammo": shooter.ammo,
            "pos": (px, py),
        })
        return True

    def shot_outcome(self, shooter_id: str, angle: float,
                     max_dist: float = 2800.0, step: float = 1.5) -> str:
        """弹道模拟（含镜面反弹）：返回炮弹最先命中的结果。

        "enemy" = 不碰墙直接命中敌人（干净直线球）；"bounce" = 反弹后才碰到敌人；
        "self" = 反弹后先打到自己；"none" = 反弹耗尽/超出范围。
        AI 只在结果为 "enemy"（干净直线命中）时开火，避免无脑射击或反弹自伤。
        """
        shooter = self.tanks.get(shooter_id)
        if not shooter or not shooter.alive:
            return "none"
        px = shooter.x + math.cos(angle) * BARREL_LEN
        py = shooter.y + math.sin(angle) * BARREL_LEN
        ang = angle
        ttl = 10
        bounces = 0
        traveled = 0.0
        while traveled < max_dist:
            hit = self.arena.shell_hit_wall(px, py, ang, step)
            if hit:
                px, py, ang, _ = hit
                bounces += 1
                ttl -= 1
                traveled += step
                if ttl <= 0:
                    return "none"
            else:
                px += math.cos(ang) * step
                py += math.sin(ang) * step
                traveled += step
            for tank in self.tanks.values():
                if not tank.alive:
                    continue
                if tank.id == shooter_id and bounces == 0:
                    continue
                if tank.team == shooter.team and tank.id != shooter_id:
                    continue
                if self.arena.circle_hits_tank(px, py, ang, tank.x, tank.y, tank.heading):
                    if tank.id == shooter_id:
                        return "self"
                    return "enemy" if bounces == 0 else "bounce"
        return "none"

    def _reload(self, tid: str) -> None:
        tank = self.tanks.get(tid)
        if tank and tank.alive:
            tank.ammo = min(MAX_SHELLS, tank.ammo + 1)

    # ---- 一击必杀 / 淘汰 / 本局结束换图 ----
    def apply_hit(self, target: Tank, source_id: str | None = None) -> int:
        """子弹命中：一击必杀，命中者本局淘汰，不立即结束本局。

        自己反弹的子弹打死自己不计分（self_kill）。仅当场上只剩 ≤1 辆存活坦克时
        本局才结束：1 秒后换新地图，所有坦克重开，最后存活者记 1 胜场，
        胜场与统计保留，直到玩家主动退出。
        """
        if (not target or not target.alive
                or self._round_reset_at is not None):
            return 0
        target.alive = False
        target.fire_cd = 0.0
        target.respawn_in = 0.0        # 本局内不再复活，等本局结束换图时统一重开
        self.death_sites[target.id] = (target.x, target.y)
        pos = (round(target.x, 1), round(target.y, 1))
        self._emit(Ev.DAMAGE_APPLIED, target.id, {
            "damage": LETHAL_DAMAGE, "lethal": True,
            "by": source_id or "", "pos": pos,
        })
        source = self.tanks.get(source_id) if source_id else None
        self_kill = bool(source_id and source_id == target.id)
        killer_team = None
        if self_kill:
            self.stats["self_kills"][target.team] = \
                self.stats["self_kills"].get(target.team, 0) + 1
        elif source and source.team != target.team:
            killer_team = source.team
        self._emit(Ev.TANK_DIED, target.id, {
            "by": source_id or "", "team": target.team,
            "killer_team": killer_team or "", "self_kill": self_kill,
            "pos": pos, "scores": dict(self.scores),
        })
        # 本局结束条件：只剩 ≤1 辆存活坦克（最后存活者赢得本局）
        survivors = [t for t in self.tanks.values() if t.alive]
        if len(survivors) <= 1:
            if survivors:
                winner = survivors[0]
                self.scores[winner.team] = self.scores.get(winner.team, 0) + 1
                winner.score += 1
            self._round_reset_at = self._elapsed + RESPAWN_DELAY
            self.bullets.clear()
        return 1

    # ---- 子弹物理：飞行 / 镜面反弹 / 命中 ----
    def step_bullets(self, dt: float) -> None:
        if dt <= 0:
            return
        self._elapsed += dt
        if self._round_reset_at is not None:
            # 换图倒计时：冻结本回合，到点后随机生成下一张地图并重置双方
            remaining = max(0.0, self._round_reset_at - self._elapsed)
            for tank in self.tanks.values():
                if not tank.alive:
                    tank.respawn_in = remaining
            if self._elapsed >= self._round_reset_at:
                self._start_new_round()
            return
        for tank in self.tanks.values():
            if tank.fire_cd > 0:
                tank.fire_cd = max(0.0, tank.fire_cd - dt)
        if not self.bullets:
            return
        max_speed = max(b.speed for b in self.bullets)
        n = max(1, int(math.ceil(dt * max_speed / 3.5)))
        sub = dt / n
        for _ in range(n):
            self._step_bullets_once(sub)
            if not self.bullets:
                break

    def _step_bullets_once(self, dt: float) -> None:
        alive: list[Bullet] = []
        for b in self.bullets:
            step = b.speed * dt
            hit_wall = self.arena.shell_hit_wall(b.pos[0], b.pos[1],
                                                 b.angle(), step)
            if hit_wall:
                hx, hy, new_angle, sid = hit_wall
                b.pos = (hx, hy)
                b.direction = (math.cos(new_angle), math.sin(new_angle))
                b.ttl -= 1
                b.bounces += 1
                self._emit(Ev.BULLET_BOUNCED, b.owner_id, {
                    "owner": b.owner_id, "pos": (round(hx, 1), round(hy, 1)),
                    "ttl": b.ttl, "bounces": b.bounces, "wall": sid,
                })
                if b.ttl <= 0:
                    self._reload(b.owner_id)
                    continue
            else:
                b.pos = (b.pos[0] + b.direction[0] * step,
                         b.pos[1] + b.direction[1] * step)
            victim = None
            for tank in self.tanks.values():
                if not tank.alive:
                    continue
                # 刚出膛（未反弹）不伤发射者；反弹后可以打死自己
                if tank.id == b.owner_id and b.bounces == 0:
                    continue
                if tank.team == b.owner_team and tank.id != b.owner_id:
                    continue
                if self.arena.circle_hits_tank(b.pos[0], b.pos[1],
                                               b.angle(), tank.x, tank.y, tank.heading):
                    victim = tank
                    break
            if victim is not None:
                if victim.id != b.owner_id:
                    self.stats["hits"][b.owner_team] = \
                        self.stats["hits"].get(b.owner_team, 0) + 1
                self.apply_hit(victim, source_id=b.owner_id)
                self._reload(b.owner_id)
                continue
            alive.append(b)
        self.bullets = alive

    def safe_tile_for(self, tid: str) -> Coord | None:
        """为 retreat 意图选安全格：远离敌人，同时避开当前炮弹的预测弹道。"""
        me = self.tanks.get(tid)
        if not me:
            return None
        enemies = [t for t in self.tanks.values()
                   if t.team != me.team and t.id != tid and t.alive]
        occupied_by_others = {t.pos for t in self.tanks.values() if t.id != tid}
        dangers: list[tuple[float, float]] = []
        for b in self.bullets:
            # 只考虑会伤到自己的炮弹：敌方炮弹，或已反弹的自己炮弹
            if b.owner_id == tid and b.bounces == 0:
                continue
            if b.owner_team == me.team and b.owner_id != tid:
                continue
            px, py = b.pos
            ang = b.angle()
            step = b.speed * 0.08
            for _ in range(10):
                hit = self.arena.shell_hit_wall(px, py, ang, step)
                if hit:
                    px, py, ang, _ = hit
                else:
                    px += math.cos(ang) * step
                    py += math.sin(ang) * step
                dangers.append((px, py))
        best, best_score = None, -1e9
        for y in range(ROWS):
            for x in range(COLS):
                c = (x, y)
                if c in occupied_by_others:
                    continue
                d = min((abs(x - e.pos[0]) + abs(y - e.pos[1])
                         for e in enemies), default=99)
                cx, cy = self.arena.cell_center(x, y)
                penalty = sum(2.0 for px, py in dangers
                              if (cx - px) ** 2 + (cy - py) ** 2 < 62 ** 2)
                score = d - penalty
                if score > best_score:
                    best, best_score = c, score
        return best

    def _emit(self, event_type: str, aid: str, payload: dict) -> None:
        if self.bus:
            ts = self.clock.now() if self.clock else 0.0
            self.bus.publish(DomainEvent(event_type, aid, payload, ts))
