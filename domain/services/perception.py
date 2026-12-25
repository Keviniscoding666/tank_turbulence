"""感知服务：把世界状态映射到 AI 黑板。

- 敌人目标选择接入 M2 Top-K（多目标时按威胁评分取第一；1v1 即最近敌人）；
- M1 按坦克粒度的 3 秒滑动窗口伤害 → threat_level；
- 弹道预测：敌方炮弹或已反弹的自弹若将在 0.9 秒内命中自己 → bullet_danger（触发行为树闪避）。
"""
from __future__ import annotations

import math

from ..algorithms.m1_stream import EventStreamService
from ..algorithms.m2_retrieval import RetrievalService, threat_score
from ..blackboard import Blackboard
from ..world import World


class PerceptionService:
    def __init__(self, world: World, stream: EventStreamService,
                 retrieval: RetrievalService | None = None):
        self.world = world
        self.stream = stream
        self.retrieval = retrieval

    @staticmethod
    def _incoming_shell(me, arena, bullets) -> bool:
        """沿反弹弹道预测 0.9 秒，判断是否有会伤到自己的炮弹即将命中。"""
        for b in bullets:
            if b.owner_id == me.id and b.bounces == 0:
                continue                    # 自己刚出膛的炮弹不伤自己
            if b.owner_team == me.team and b.owner_id != me.id:
                continue                    # 队友炮弹
            dx, dy = me.x - b.pos[0], me.y - b.pos[1]
            if dx * dx + dy * dy > 300 * 300:
                continue
            px, py = b.pos
            ang = b.angle()
            step = b.speed * 0.05
            for _ in range(18):             # 0.9 秒（炮弹变慢后提前预判）
                hit = arena.shell_hit_wall(px, py, ang, step)
                if hit:
                    px, py, ang, _ = hit
                else:
                    px += math.cos(ang) * step
                    py += math.sin(ang) * step
                if math.hypot(px - me.x, py - me.y) < 28:
                    return True
        return False

    def sync(self, bb: Blackboard) -> Blackboard:
        me = self.world.tank(bb.self_id)
        if not me:
            return bb
        bb.self_pos = me.pos
        bb.self_ammo = me.ammo
        bb.carry = me.carry
        bb.shield = me.shield
        bb.map_version = self.world.map_version
        # 只把当前真正可拾取的道具写入黑板，避免 AI 追着已无法拾取的同类道具停住
        pickups = [(abs(p.pos[0] - me.pos[0]) + abs(p.pos[1] - me.pos[1]), p.pos)
                   for p in self.world.pickups.values()
                   if not p.taken
                   and not (p.kind == "shield" and me.shield)
                   and not (p.kind != "shield" and me.carry is not None)]
        if pickups:
            bb.pickup_dist, bb.nearest_pickup = min(pickups, key=lambda x: x[0])
        else:
            bb.nearest_pickup, bb.pickup_dist = None, 999

        enemies = [t for t in self.world.tanks.values()
                   if t.alive and t.team != me.team]
        if enemies:
            primary = None
            if self.retrieval is not None and len(enemies) > 1:
                ranked = self.retrieval.top_k(
                    enemies, 1, lambda t: threat_score(t, me), "heap")
                primary = ranked[0] if ranked else None
            nearest = primary or min(enemies, key=lambda t: (
                abs(t.pos[0] - me.pos[0]) + abs(t.pos[1] - me.pos[1])))
            bb.nearest_enemy_id = nearest.id
            bb.nearest_enemy_dist = (abs(nearest.pos[0] - me.pos[0])
                                     + abs(nearest.pos[1] - me.pos[1]))
        else:
            bb.nearest_enemy_id = None
            bb.nearest_enemy_dist = 999

        # M1 滑动窗口（按坦克）→ 威胁等级；ai force threat 可覆盖
        bb.damage_3s = self.stream.damage_in_last(3.0, bb.self_id)
        computed = "HIGH" if bb.damage_3s >= 30 else (
            "MED" if bb.damage_3s > 0 else "LOW")
        bb.threat_level = bb.forced_threat or computed
        bb.bullet_danger = self._incoming_shell(me, self.world.arena,
                                                self.world.bullets)
        bb.safe_tile = self.world.safe_tile_for(bb.self_id)
        return bb
