"""算法与领域规则单元测试（零第三方依赖，不需要 pygame）。

运行：python -m unittest discover -s tests -v
"""
from __future__ import annotations

import itertools
import math
import os
import random
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from domain.algorithms.m1_stream import EventStreamService
from domain.algorithms.m2_retrieval import RetrievalService
from domain.algorithms.m3_decision import DecisionService, knapsack
from domain.algorithms.m4_pathfinding import (AStarStrategy, BfsStrategy,
                                             DijkstraStrategy, PathfindingService)
from domain.algorithms.m5_command import CommandService, Trie
from domain.arena import COLS, ROWS, Arena
from domain.blackboard import Blackboard
from domain.events import DomainEvent, Ev
from domain.model import BattleMap, FLOOR, MUD, WALL, Item, Tank
from domain.world import World
from infrastructure.clock import FakeClock
from infrastructure.event_bus import InMemoryEventBus


class M1StreamTests(unittest.TestCase):
    def test_sliding_window_per_entity_expiry_and_replay(self):
        clock = FakeClock()
        bus = InMemoryEventBus()
        svc = EventStreamService(clock, bus)
        svc.bind_to_bus(bus)
        bus.publish(DomainEvent(Ev.DAMAGE_APPLIED, "t1", {"damage": 100, "lethal": True}))
        clock.advance(2.0)
        bus.publish(DomainEvent(Ev.DAMAGE_APPLIED, "t2", {"damage": 30, "lethal": True}))
        self.assertEqual(svc.damage_in_last(3.0, "t1"), 100)
        self.assertEqual(svc.damage_in_last(3.0, "t2"), 30)
        self.assertEqual(svc.damage_in_last(3.0), 130)
        clock.advance(2.0)                        # t1 的伤害已过期（4s > 3s）
        self.assertEqual(svc.damage_in_last(3.0, "t1"), 0)
        self.assertEqual(svc.damage_in_last(3.0, "t2"), 30)
        svc.clear_entity("t2")                    # 复活清除该坦克窗口
        self.assertEqual(svc.damage_in_last(3.0, "t2"), 0)
        clock.advance(4.0)
        self.assertEqual(svc.damage_in_last(3.0), 0)
        self.assertEqual(svc.pending(), 2)        # FIFO 队列
        self.assertEqual(svc.poll().type, Ev.DAMAGE_APPLIED)
        self.assertEqual(svc.undo().type, Ev.DAMAGE_APPLIED)
        self.assertEqual(len(svc.replay(5)), 2)
        self.assertEqual([e.seq for e in svc.replay(2)], [1, 2])


class M2RetrievalTests(unittest.TestCase):
    def test_quicksort_binary_search_and_topk(self):
        rng = random.Random(11)
        vals = [rng.randint(0, 20) for _ in range(300)]
        desc = RetrievalService.quicksort(vals, lambda x: x, reverse=True)
        asc = RetrievalService.quicksort(vals, lambda x: x, reverse=False)
        self.assertEqual(desc, sorted(vals, reverse=True))
        self.assertEqual(asc, sorted(vals))
        uniq = sorted(rng.sample(range(10000), 300))
        self.assertEqual(RetrievalService.binary_search(uniq, uniq[77]), 77)
        self.assertEqual(RetrievalService.binary_search(uniq, -1), -1)
        self.assertEqual(RetrievalService.lower_bound(uniq, uniq[10]), 10)
        pos = RetrievalService.binary_search(asc, asc[77])
        self.assertGreaterEqual(pos, 0)
        self.assertEqual(asc[pos], asc[77])

        svc = RetrievalService()
        ents = [Tank(id=f"t{i}") for i in range(50)]
        score = {e.id: rng.random() for e in ents}
        heap_top = svc.top_k(ents, 5, lambda e: score[e.id], "heap")
        sort_top = svc.top_k(ents, 5, lambda e: score[e.id], "sort")
        self.assertEqual([e.id for e in heap_top], [e.id for e in sort_top])
        self.assertEqual([score[e.id] for e in heap_top],
                         sorted(score.values(), reverse=True)[:5])

    def test_hash_index_and_quicksort_duplicates(self):
        svc = RetrievalService()
        svc.index([Tank(id=f"x{i}") for i in range(10)])
        self.assertIsNotNone(svc.by_id("x9"))
        self.assertIsNone(svc.by_id("nope"))
        # 全相等数组不应触发快排退化/递归溢出
        vals = [1] * 5000
        self.assertEqual(RetrievalService.quicksort(vals, lambda x: x), vals)


class M3DecisionTests(unittest.TestCase):
    def test_knapsack_matches_bruteforce(self):
        rng = random.Random(6)
        for _ in range(30):
            n = rng.randint(0, 9)
            cap = rng.randint(1, 8)
            items = [Item(f"i{i}", "x", rng.randint(1, 4), rng.randint(1, 20))
                     for i in range(n)]
            plan = knapsack(items, cap)
            best = 0
            for r in range(n + 1):
                for combo in itertools.combinations(items, r):
                    if sum(i.weight for i in combo) <= cap:
                        best = max(best, sum(i.value for i in combo))
            self.assertEqual(plan.value, best)
            self.assertLessEqual(plan.chosen_weight, cap)
            self.assertEqual(sum(i.value for i in plan.chosen), plan.value)

    def test_behavior_tree_priority_branches(self):
        svc = DecisionService()
        # 1) 威胁 HIGH → 危险撤退
        bb = Blackboard(self_id="a", threat_level="HIGH", nearest_enemy_id="b",
                        nearest_enemy_dist=2, self_ammo=5, safe_tile=(1, 1))
        self.assertEqual(svc.think(bb).kind, "retreat")
        self.assertIn("危险撤退", " ".join(svc.trace()))
        # 2) 炮弹来袭弹道预测 → 同样撤退
        bb = Blackboard(self_id="a", bullet_danger=True, nearest_enemy_id="b",
                        nearest_enemy_dist=2, self_ammo=5)
        self.assertEqual(svc.think(bb).kind, "retreat")
        # 3) 攻击
        bb = Blackboard(self_id="a", nearest_enemy_id="b", nearest_enemy_dist=2,
                        self_ammo=5)
        self.assertEqual(svc.think(bb).kind, "attack")
        # 4) 弹药为 0 时不能攻击 → 落到追击
        bb = Blackboard(self_id="a", nearest_enemy_id="b", nearest_enemy_dist=2,
                        self_ammo=0)
        self.assertEqual(svc.think(bb).kind, "chase")
        # 5) 远距离追击
        bb = Blackboard(self_id="a", nearest_enemy_id="b", nearest_enemy_dist=8)
        self.assertEqual(svc.think(bb).kind, "chase")
        # 6) 无敌人 → 巡逻兜底
        bb = Blackboard(self_id="a", nearest_enemy_id=None)
        self.assertEqual(svc.think(bb).kind, "patrol")


class M4PathfindingTests(unittest.TestCase):
    @staticmethod
    def _weighted_map():
        w, h = 15, 10
        grid = [[FLOOR] * w for _ in range(h)]
        for x in range(w):
            grid[0][x] = grid[h - 1][x] = WALL
        for y in range(h):
            grid[y][0] = grid[y][w - 1] = WALL
        for y in range(1, 5):
            for x in range(1, 10):
                grid[y][x] = MUD           # 泥地（代价 3）
        for y in (4, 5):
            grid[y][8] = WALL
        return BattleMap(w, h, grid)

    def test_astar_optimal_and_fewer_expansions(self):
        m = self._weighted_map()
        start, goal = (1, 1), (13, 8)
        bfs = BfsStrategy().find(m, start, goal)
        dij = DijkstraStrategy().find(m, start, goal)
        ast = AStarStrategy().find(m, start, goal)
        self.assertTrue(bfs.found and dij.found and ast.found)
        self.assertAlmostEqual(dij.cost, ast.cost)       # A* 保持代价最优
        self.assertLessEqual(dij.cost, bfs.cost)         # BFS 无视泥地代价
        self.assertLess(ast.expanded, dij.expanded)
        self.assertLessEqual(ast.expanded, bfs.expanded)

    def test_arena_maze_all_algorithms_consistent(self):
        arena = Arena(2026)
        m = BattleMap(COLS, ROWS, [[FLOOR] * COLS for _ in range(ROWS)])
        m.passable = arena.passable
        svc = PathfindingService()
        bfs, dij, ast = svc.compare(m, (1, 1), (COLS - 2, ROWS - 2), rounds=2)
        self.assertTrue(all(r.found for r in (bfs, dij, ast)))
        self.assertAlmostEqual(dij.cost, ast.cost)
        self.assertAlmostEqual(bfs.cost, ast.cost)
        self.assertLess(ast.expanded, dij.expanded)

    def test_fine_graph_and_smoothing(self):
        world = World(seed=2026)
        fg = world.fine_graph
        sp = fg.point_to_grid(world.arena.cell_center(1, 1))
        if not fg.is_walkable(sp):
            sp = next(iter(fg._walkable))
        gp = fg.point_to_grid(world.arena.cell_center(COLS - 2, ROWS - 2))
        if not fg.is_walkable(gp):
            gp = next(iter(fg._walkable))
        res = PathfindingService().plan_points("astar", fg, fg.grid_to_point(sp),
                                               fg.grid_to_point(gp))
        self.assertTrue(res.found)
        self.assertGreater(len(res.path), 1)
        for a, b in zip(res.path, res.path[1:]):
            self.assertTrue(world.arena.line_clear(a[0], a[1], b[0], b[1],
                                                   world.fine_graph.clearance))

    def test_random_map_variety_connectivity_and_regenerate(self):
        sigs = set()
        for seed in (1, 2, 3, 2026, 42):
            arena = Arena(seed)
            seen = {(0, 0)}
            stack = [(0, 0)]
            while stack:
                x, y = stack.pop()
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    nb = (x + dx, y + dy)
                    if (0 <= nb[0] < COLS and 0 <= nb[1] < ROWS
                            and nb not in seen and arena.passable((x, y), nb)):
                        seen.add(nb)
                        stack.append(nb)
            self.assertEqual(len(seen), COLS * ROWS)   # 任意随机地图全图连通
            self.assertGreater(len(arena.segments), 0)
            sigs.add(frozenset(arena._open_edges))
        self.assertGreaterEqual(len(sigs), 4)          # 不同 seed 地图结构不同

        world = World(seed=2026)
        old_ver = world.map_version
        world.add_tank("player", human=True)
        new_seed = world.regenerate()
        self.assertNotEqual(new_seed, 2026)
        self.assertGreater(world.map_version, old_ver)
        self.assertEqual(len(world.tanks), 0)

    def test_nearest_walkable_point_snaps_near_pointer(self):
        world = World(seed=2026)
        fg = world.fine_graph
        seg = world.arena.segments[0]
        mid = ((seg.x1 + seg.x2) / 2, (seg.y1 + seg.y2) / 2)   # 墙线中点（不可通行）
        near = fg.nearest_walkable_point(mid)
        self.assertTrue(fg.is_walkable(fg.point_to_grid(near)))
        self.assertLess(math.hypot(near[0] - mid[0], near[1] - mid[1]), 60.0)
        # 指针在竞技场外：先夹回场内，再吸附最近可通行点
        far = fg.nearest_walkable_point((-500.0, 5000.0))
        self.assertTrue(fg.is_walkable(fg.point_to_grid(far)))


class M5CommandTests(unittest.TestCase):
    def test_trie_completion_and_greedy_schedule(self):
        bus = InMemoryEventBus()
        svc = CommandService(bus)
        self.assertIn("plan", svc.complete("pl"))
        self.assertIn("spawn", svc.complete("sp"))
        trie = Trie(["abc", "abd", "b"])
        self.assertEqual(trie.completions("ab"), ["abc", "abd"])
        cmds = [svc.parse(x) for x in
                ["replay last 6", "plan astar 1,1 9,9", "fire t2",
                 "spawn 1", "reset"]]
        order = [c.name for c in svc.schedule(cmds)]
        self.assertEqual(order, ["reset", "spawn", "fire", "plan", "replay"])
        self.assertIsNotNone(svc.parse("g 1"))
        self.assertIsNone(svc.parse("zzz"))


class DomainCombatTests(unittest.TestCase):
    @staticmethod
    def _open_pair(world):
        return next(((x, y), (x + 1, y)) for y in range(ROWS)
                    for x in range(COLS - 1) if world.arena.passable((x, y), (x + 1, y)))

    def test_direct_shot_outcome_and_one_hit_kill(self):
        bus = InMemoryEventBus()
        world = World(seed=2026, bus=bus, clock=FakeClock())
        p_pos, e_pos = self._open_pair(world)
        a = world.add_tank("player", p_pos, human=True)
        b = world.add_tank("enemy", e_pos)
        ang = __import__("math").atan2(b.y - a.y, b.x - a.x)
        self.assertEqual(world.shot_outcome(a.id, ang), "enemy")
        self.assertTrue(world.fire(a.id, b.id))
        self.assertFalse(world.fire(a.id, b.id))       # 冷却中不能连射
        world.step_bullets(0.5)
        self.assertFalse(b.alive)                      # 一击必杀
        self.assertEqual(world.scores["player"], 1)
        self.assertEqual(world.stats["hits"]["player"], 1)

    def test_own_ricochet_kills_shooter_without_score(self):
        world = World(seed=2026, bus=InMemoryEventBus(), clock=FakeClock())
        cell = next(((x, y)) for y in range(ROWS) for x in range(COLS - 1)
                    if not world.arena.passable((x, y), (x + 1, y)))
        a = world.add_tank("player", cell, human=True)
        # 朝右侧紧贴的墙开火：反弹后沿原路返回打死自己
        self.assertEqual(world.shot_outcome(a.id, 0.0), "self")
        self.assertTrue(world.fire_toward(a.id, (a.x + 200, a.y)))
        world.step_bullets(0.6)
        self.assertFalse(a.alive)
        self.assertEqual(world.scores, {"player": 0, "enemy": 0})
        self.assertEqual(world.stats["self_kills"]["player"], 1)

    def test_turret_always_matches_heading_and_click_fires_toward_pointer(self):
        world = World(seed=2026, bus=InMemoryEventBus(), clock=FakeClock())
        p_pos, e_pos = self._open_pair(world)
        a = world.add_tank("player", p_pos, human=True)
        world.add_tank("enemy", e_pos)
        # 点击方向 = 车头/炮口方向：开火瞬间两者一起转向指针并沿该方向出膛
        pdir = -0.6
        world.fire_toward(a.id, (a.x + math.cos(pdir) * 100,
                                 a.y + math.sin(pdir) * 100))
        bullet = world.bullets[-1]
        self.assertAlmostEqual(bullet.angle(), pdir, places=3)
        self.assertAlmostEqual(a.heading, pdir, places=3)
        self.assertAlmostEqual(a.angle, pdir, places=3)
        # 沿路径行驶后炮口仍与车头严格同向
        world.drive_pursuit(a.id, [(a.x + 60, a.y + 10)], 0.05, speed=50)
        self.assertAlmostEqual(a.angle, a.heading, places=9)

    def test_barrel_collision_volume_blocks_wall_penetration(self):
        from domain.arena import CELL
        arena = Arena(2026)
        wall = None
        for y in range(ROWS):
            for x in range(COLS - 1):
                if not arena.passable((x, y), (x + 1, y)):
                    wall = (x, y)
                    break
            if wall:
                break
        lx, ly = wall
        wx = (lx + 1) * CELL
        cy = ly * CELL + CELL / 2
        # 炮口胶囊要求炮口中心线距墙中心线 >= WALL_W/2 + BARREL_R (=6)
        # 中心距墙 27 = BARREL_LEN(21)+6 时刚好贴墙；再近 1px 炮口就会穿墙
        self.assertTrue(arena.tank_fits(wx - 27.1, cy, 0.0))
        self.assertFalse(arena.tank_fits(wx - 26.0, cy, 0.0))
        # 同位置炮口背对墙时仍可容纳（证明是炮口碰撞体积在起作用）
        self.assertTrue(arena.tank_fits(wx - 20.0, cy, math.pi))

        world = World(seed=2026, bus=InMemoryEventBus(), clock=FakeClock())
        a = world.add_tank("player", (lx, ly), human=True)
        a.heading = a.angle = a.move_heading = 0.0   # 正对右墙
        for _ in range(30):
            world.drive_manual(a.id, 0.0, 1.0, 0.1, speed=85.0)
            self.assertTrue(arena.tank_fits(a.x, a.y, a.heading))
        self.assertGreaterEqual(wx - a.x, 27.0)       # 炮口抵墙停下，不穿墙
        self.assertLess(wx - a.x, 42.0)               # 确实开到墙前

        # 靠近墙转向墙：炮口被挡，停在合法角度且全程不穿墙
        a.x, a.y = wx - 18.0, cy
        a.heading = a.angle = a.move_heading = math.pi
        self.assertTrue(arena.tank_fits(a.x, a.y, a.heading))
        for _ in range(90):
            world.rotate_toward(a.id, 0.0, 1 / 60, turn_rate=16.0)
            self.assertTrue(arena.tank_fits(a.x, a.y, a.heading))
        self.assertGreater(a.heading, 0.8)            # 不能完全转向墙面
        self.assertLess(a.heading, math.pi)

    def test_drive_manual_tank_controls_turn_and_forward_backward(self):
        world = World(seed=2026, bus=InMemoryEventBus(), clock=FakeClock())
        p_pos, _ = self._open_pair(world)
        a = world.add_tank("player", p_pos, human=True)
        a.heading = a.angle = a.move_heading = 0.0
        x0, y0 = a.x, a.y
        # D 顺时针原地旋转：车头/炮口同向，位置不变
        self.assertTrue(world.drive_manual(a.id, 1.0, 0.0, 0.2, speed=50))
        self.assertGreater(a.heading, 0.0)
        self.assertAlmostEqual(a.angle, a.heading, places=9)
        self.assertEqual((a.x, a.y), (x0, y0))
        # A 逆时针原地旋转
        h1 = a.heading
        self.assertTrue(world.drive_manual(a.id, -1.0, 0.0, 0.2, speed=50))
        self.assertLess(a.heading, h1)
        self.assertAlmostEqual(a.angle, a.heading, places=9)
        # W 沿车头前进、S 沿车头反方向后退，车头朝向保持不变
        a.heading = a.angle = a.move_heading = 0.0
        x1, y1 = a.x, a.y
        self.assertTrue(world.drive_manual(a.id, 0.0, 1.0, 0.2, speed=50))
        self.assertGreater(a.x, x1 + 5.0)
        self.assertAlmostEqual(a.heading, 0.0, places=9)
        x2, y2 = a.x, a.y
        self.assertTrue(world.drive_manual(a.id, 0.0, -1.0, 0.2, speed=50))
        self.assertLess(a.x, x2 - 5.0)
        self.assertAlmostEqual(a.heading, 0.0, places=9)
        # 零输入原地不动
        x3, y3, h3 = a.x, a.y, a.heading
        self.assertFalse(world.drive_manual(a.id, 0.0, 0.0, 0.2))
        self.assertEqual((a.x, a.y, a.heading), (x3, y3, h3))
        # J 沿车头/炮口方向开火
        self.assertTrue(world.fire_along(a.id, a.heading))
        self.assertAlmostEqual(world.bullets[-1].angle(), a.heading, places=5)

    def test_free_facing_moves_along_path_without_turning_head(self):
        world = World(seed=2026, bus=InMemoryEventBus(), clock=FakeClock())
        p_pos, _ = self._open_pair(world)
        a = world.add_tank("player", p_pos, human=True)
        a.heading = 1.0
        a.angle = 1.0
        a.move_heading = 0.0          # 路径移动方向向右
        x0, y0 = a.x, a.y
        world.drive_pursuit(a.id, [(a.x + 50, a.y)], 0.1, speed=60,
                            free_facing=True)
        self.assertGreater(a.x, x0 + 0.5)          # 沿路径移动
        self.assertAlmostEqual(a.heading, 1.0)     # 车头保持朝向指针
        self.assertAlmostEqual(a.angle, 1.0)       # 炮口与车头同向

    def test_each_kill_switches_map_and_keeps_score(self):
        world = World(seed=2026, bus=InMemoryEventBus(), clock=FakeClock())
        world.deterministic_rounds = True
        p_pos, e_pos = self._open_pair(world)
        a = world.add_tank("player", p_pos, human=True)
        b = world.add_tank("enemy", e_pos)
        old_seed, old_ver = world.seed, world.map_version
        world.fire(a.id, b.id)
        world.step_bullets(0.5)
        self.assertFalse(b.alive)
        self.assertEqual(world.scores["player"], 1)
        self.assertTrue(world.round_resetting)
        self.assertFalse(world.can_fire(a.id)[0])      # 换图过渡期间冻结开火
        world.step_bullets(1.2)
        self.assertNotEqual(world.seed, old_seed)
        self.assertGreater(world.map_version, old_ver)
        self.assertEqual(world.round_no, 2)
        self.assertTrue(a.alive and b.alive)
        self.assertFalse(world.round_resetting)
        self.assertEqual(world.scores["player"], 1)
        self.assertEqual((a.ammo, b.ammo), (5, 5))
        # 第二次击毁：继续换新地图，比分累加到 2
        seed2 = world.seed
        world.apply_hit(b, source_id=a.id)
        self.assertTrue(world.round_resetting)
        self.assertEqual(world.scores["player"], 2)
        world.step_bullets(1.2)
        self.assertNotEqual(world.seed, seed2)
        self.assertEqual(world.round_no, 3)
        self.assertTrue(a.alive and b.alive)
        self.assertEqual(world.scores["player"], 2)

    def test_respawn_restores_state(self):
        world = World(seed=2026, bus=InMemoryEventBus(), clock=FakeClock())
        p_pos, e_pos = self._open_pair(world)
        a = world.add_tank("player", p_pos, human=True)
        b = world.add_tank("enemy", e_pos)
        world.fire(a.id, b.id)
        world.step_bullets(0.5)
        self.assertFalse(b.alive)
        world.step_bullets(1.2)
        self.assertTrue(b.alive)
        self.assertEqual(b.ammo, 5)
        self.assertEqual(b.fire_cd, 0.0)


    def test_pickups_spawn_on_touch_and_pierce_beam_kills_through_wall(self):
        world = World(seed=2026, bus=InMemoryEventBus(), clock=FakeClock())
        p_pos, e_pos = self._open_pair(world)
        a = world.add_tank("player", p_pos, human=True)
        b = world.add_tank("enemy", e_pos)
        world.spawn_pickups()
        self.assertEqual(len(world.pickups), 9)
        self.assertEqual([sum(1 for p in world.pickups.values() if p.kind == k)
                          for k in ("pierce_beam", "remote_missile", "shield")],
                         [3, 3, 3])
        beam_p = next(p for p in world.pickups.values() if p.kind == "pierce_beam")
        # 压到道具图标即拾取
        a.x, a.y = beam_p.x, beam_p.y
        world.check_pickups()
        self.assertEqual(a.carry, "pierce_beam")
        self.assertNotIn(beam_p.id, world.pickups)
        # 朝敌人开火：发射穿墙光束，一次性消耗并击杀
        ang = math.atan2(b.y - a.y, b.x - a.x)
        self.assertTrue(world.fire_toward(a.id, (b.x, b.y)))
        self.assertIsNone(a.carry)
        self.assertTrue(world.beams)
        self.assertFalse(b.alive)
        self.assertEqual(world.scores["player"], 1)
        # 下一次开火恢复普通炮弹
        world.step_bullets(1.2)
        self.assertTrue(world.fire_toward(a.id, (a.x + 100, a.y)))
        self.assertTrue(world.bullets)

    def test_remote_missile_kills_and_expires_after_30s(self):
        world = World(seed=2026, bus=InMemoryEventBus(), clock=FakeClock())
        p_pos, e_pos = self._open_pair(world)
        a = world.add_tank("player", p_pos, human=True)
        world.spawn_pickups()
        mp = next(p for p in world.pickups.values() if p.kind == "remote_missile")
        a.x, a.y = mp.x, mp.y
        world.check_pickups()
        self.assertEqual(a.carry, "remote_missile")
        self.assertTrue(world.fire_toward(a.id, (a.x + 100, a.y)))
        self.assertIsNone(a.carry)
        self.assertEqual(len(world.missiles), 1)
        # 30s 未命中自动消失
        for _ in range(301):
            world.step_missiles(0.1)
        self.assertEqual(world.missiles, [])
        self.assertTrue(world.fire_toward(a.id, (a.x + 100, a.y)))
        self.assertTrue(world.bullets)
        # 重新获得导弹并命中敌人：与子弹同理一击必杀
        world.bullets.clear()
        a.x, a.y = world.arena.cell_center(*p_pos)
        a.carry = "remote_missile"
        b = world.add_tank("enemy", e_pos)
        world.fire_toward(a.id, (b.x, b.y))
        self.assertEqual(len(world.missiles), 1)
        world.step_missiles(0.6)
        self.assertFalse(b.alive)
        self.assertEqual(world.missiles, [])


    def test_shield_blocks_one_lethal_hit_then_expires(self):
        world = World(seed=2026, bus=InMemoryEventBus(), clock=FakeClock())
        p_pos, e_pos = self._open_pair(world)
        a = world.add_tank("player", p_pos, human=True)
        b = world.add_tank("enemy", e_pos)
        world.spawn_pickups()
        shield_p = next(p for p in world.pickups.values() if p.kind == "shield")
        b.x, b.y = shield_p.x, shield_p.y
        world.check_pickups()
        self.assertTrue(b.shield)
        # 第一次致命伤害被护盾抵消：坦克存活、不计分、不换图
        self.assertEqual(world.apply_hit(b, source_id=a.id), 0)
        self.assertTrue(b.alive)
        self.assertFalse(b.shield)
        self.assertEqual(world.scores["player"], 0)
        self.assertFalse(world.round_resetting)
        # 第二次致命伤害正常击杀
        self.assertEqual(world.apply_hit(b, source_id=a.id), 1)
        self.assertFalse(b.alive)
        self.assertEqual(world.scores["player"], 1)
        self.assertTrue(world.round_resetting)


if __name__ == "__main__":
    unittest.main()
