"""AI 控制器：感知 → 行为树决策 → 寻路，产出可观察的意图与路径。"""
from __future__ import annotations

import math

from ..algorithms.m3_decision import DecisionService
from ..algorithms.m4_pathfinding import PathfindingService
from ..blackboard import Blackboard
from ..model import Intent, PathResult
from ..world import World
from .perception import PerceptionService


class AIController:
    def __init__(self, world: World, perception: PerceptionService,
                 decision: DecisionService, pathfinding: PathfindingService):
        self.world = world
        self.perception = perception
        self.decision = decision
        self.pathfinding = pathfinding
        self.blackboards: dict[str, Blackboard] = {}
        self.last_path: dict[str, PathResult] = {}
        self.last_intent: dict[str, Intent] = {}

    def think(self, tank_id: str, algo: str = "astar",
              source: str = "command") -> tuple[Intent, PathResult | None]:
        bb = self.blackboards.setdefault(tank_id, Blackboard(self_id=tank_id))
        self.perception.sync(bb)
        intent = self.decision.think(bb, source=source)   # M3 行为树
        self.last_intent[tank_id] = intent

        me = self.world.tank(tank_id)
        if not me or not me.alive:
            return intent, None
        goal = self._goal_for(intent, bb)
        if goal is None:
            # 目标已被淘汰/无有效目标：清掉旧路径，避免沿过期路径走完就停住
            self.last_path.pop(tank_id, None)
            return intent, None
        # 精细坐标寻路：AI 目标也转成像素点，与玩家共用同一套精细图 A*
        if (len(goal) == 2 and isinstance(goal[0], int) and isinstance(goal[1], int)
                and self.world.map.in_bounds(goal)):
            goal_px = self.world.arena.cell_center(*goal)
        else:
            goal_px = (float(goal[0]), float(goal[1]))
        path = self.pathfinding.plan_points(algo, self.world.fine_graph,
                                            (me.x, me.y), goal_px,
                                            source=source, owner=tank_id)
        self.last_path[tank_id] = path
        return intent, path

    def _goal_for(self, intent: Intent, bb: Blackboard):
        if intent.kind == "retreat":
            return bb.safe_tile
        if intent.kind == "pickup":
            return bb.nearest_pickup
        if intent.kind in ("attack", "chase"):
            t = self.world.tank(intent.target_id or "")
            if not t or not t.alive:
                return None
            me = self.world.tank(bb.self_id)
            # 贴脸时不挤向敌人中心（那样路径为空会停在原地），改走远离方向拉开距离
            if me and math.hypot(t.x - me.x, t.y - me.y) < 46.0:
                return bb.safe_tile
            return (t.x, t.y)
        # patrol：走到地图对角，演示寻路
        return (self.world.map.width - 2, self.world.map.height - 2)
