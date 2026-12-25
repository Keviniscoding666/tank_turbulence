"""核心数据模型与规则常量：坦克、子弹、补给条目(背包 DP 用)、地图、命令、意图、路径结果。"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal

Coord = tuple[int, int]

FLOOR, WALL, MUD, RUBBLE = 0, 1, 2, 3
TERRAIN_COST = {FLOOR: 1, MUD: 3, RUBBLE: 2}
TERRAIN_NAME = {FLOOR: ".", WALL: "#", MUD: "~", RUBBLE: "+"}

# ---- 对局规则常量（参考 TankTrouble：一击必杀 + 镜面反弹 + 自弹可自伤）----
MAX_SHELLS = 5              # 同时在场炮弹上限（炮弹消失后返还）
FIRE_COOLDOWN = 0.35        # 开火冷却（秒）
RESPAWN_DELAY = 1.0         # 本局结束到换图重开的过渡时间（秒）
# 无限对局：不设获胜分数上限，胜场（击毁数）持续累计，直到玩家主动退出
BAG_CAPACITY = 6            # 0-1 背包 DP 容量（仅用于 M3 补给清单优化演示）
LETHAL_DAMAGE = 100         # 一击必杀在事件流中的伤害权重（M1 滑动窗口）
BULLET_SPEED = 175.0        # 炮弹速度（像素/秒，放慢操作节奏）


@dataclass
class Tank:
    id: str
    team: str = "enemy"             # player / enemy
    pos: Coord = (0, 0)             # 所在格（寻路 / 日志用）
    ammo: int = MAX_SHELLS
    state: str = "patrol"
    path: list[Coord] = field(default_factory=list)
    x: float = 0.0                  # 连续像素坐标（渲染 / 碰撞）
    y: float = 0.0
    angle: float = 0.0              # 炮口朝向：始终与车身 heading 同步，不独立旋转
    heading: float = 0.0            # 车头/炮口朝向（玩家跟鼠标指针方向；AI 跟路径）
    move_heading: float = 0.0       # 沿 A* 路径移动的内部朝向（与车头朝向解耦，支持面向指针绕墙行进）
    alive: bool = True
    score: int = 0
    human: bool = False             # True = 玩家操控；False = AI 控制器驱动
    fire_cd: float = 0.0            # 开火冷却计时
    respawn_in: float = 0.0         # >0 表示本局结束后换图重开的倒计时

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "team": self.team, "pos": self.pos,
                "ammo": self.ammo, "state": self.state,
                "alive": self.alive, "human": self.human}


@dataclass
class Bullet:
    id: str
    pos: tuple[float, float]        # 连续像素坐标
    direction: tuple[float, float]  # 单位方向向量
    owner_id: str
    owner_team: str = "enemy"
    damage: int = LETHAL_DAMAGE     # 事件流滑动窗口统计用（一击必杀）
    ttl: int = 10                   # 碰墙反弹次数计数，归零消失（参考 TankTrouble）
    speed: float = BULLET_SPEED     # 像素 / 秒（放慢后的炮弹速度）
    bounces: int = 0                # 已反弹次数：0 时不会误伤发射者自己，反弹后可自伤

    def angle(self) -> float:
        return math.atan2(self.direction[1], self.direction[0])

    def position(self) -> tuple[float, float]:
        return self.pos


@dataclass
class Item:
    """0-1 背包 DP 的条目录入（M3 算法演示用，不参与实时战斗）。"""
    id: str
    kind: str
    weight: int
    value: int
    pos: Coord = (0, 0)


@dataclass
class Obstacle:
    pos: Coord
    kind: str = "wall"              # wall / rubble
    hp: int = 0


@dataclass
class BattleMap:
    width: int
    height: int
    terrain: list[list[int]]
    obstacles: dict[Coord, Obstacle] = field(default_factory=dict)
    passable: Any = None   # 可选回调 passable(a: Coord, b: Coord) -> bool（线段墙用）

    def in_bounds(self, c: Coord) -> bool:
        return 0 <= c[0] < self.width and 0 <= c[1] < self.height

    def cost(self, c: Coord) -> int | None:
        """返回进入该格的代价；墙返回 None 表示不可通行。"""
        if not self.in_bounds(c):
            return None
        return TERRAIN_COST.get(self.terrain[c[1]][c[0]])

    def is_walkable(self, c: Coord) -> bool:
        return self.cost(c) is not None and c not in self.obstacles

    def can_move(self, a: Coord, b: Coord) -> bool:
        """从 a 到 b 是否可通行（考虑线段墙）。"""
        if not self.is_walkable(b):
            return False
        if self.passable is None:
            return True
        return bool(self.passable(a, b))


@dataclass
class Command:
    name: str
    args: list[str] = field(default_factory=list)
    priority: int = 0
    raw: str = ""

    def arg(self, i: int, default: str = "") -> str:
        return self.args[i] if i < len(self.args) else default


@dataclass
class Intent:
    kind: Literal["attack", "retreat", "chase", "patrol"]
    target_id: str | None = None
    target_pos: Coord | None = None


@dataclass
class PathOptions:
    avoid_enemies: bool = False
    avoid_radius: int = 2
    terrain_aware: bool = True
    avoid_points: list[Coord] = field(default_factory=list)


@dataclass
class PathResult:
    algorithm: str
    found: bool
    path: list = field(default_factory=list)                 # 格子路径 或 精细像素坐标
    expanded: int = 0
    cost: float = 0.0
    elapsed_ms: float = 0.0
    visited_order: list = field(default_factory=list)        # 扩展顺序（格子坐标）
    points: list[tuple[float, float]] = field(default_factory=list)  # 精细像素路径

    def summary(self) -> str:
        return (f"algo={self.algorithm} found={self.found} expanded={self.expanded} "
                f"cost={self.cost:.0f} steps={len(self.path)} ms={self.elapsed_ms:.3f}")
