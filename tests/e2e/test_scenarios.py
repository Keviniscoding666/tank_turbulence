"""端到端集成测试（5 条）：
E2E-1 命令驱动完整闭环：一击必杀、计分、复活；反弹自伤自弹可杀自己
E2E-2 威胁/炮弹来袭 → M1 滑动窗口 → M3 危险撤退 → M4 A* 规划
E2E-3 M2 推荐 + M3 0-1 背包 DP 与暴力枚举一致
E2E-4 三算法对比 + M5 贪心调度 + Trie 补全 + 回放 + 哈希查询
E2E-5 AI 安全开火不自杀（25s 仿真）+ 动态难度 + 终局冻结 + reset

运行：python -m unittest tests.e2e.test_scenarios -v（在 tank_turbulence 目录下）
"""
from __future__ import annotations

import itertools
import math
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from application.use_cases import UseCases
from domain.algorithms.m1_stream import EventStreamService
from domain.algorithms.m2_retrieval import RetrievalService
from domain.algorithms.m3_decision import DecisionService, supply_demo_items
from domain.algorithms.m4_pathfinding import PathfindingService
from domain.algorithms.m5_command import CommandService
from domain.arena import COLS, ROWS
from domain.events import Ev
from domain.world import World
from infrastructure.clock import FakeClock
from infrastructure.event_bus import InMemoryEventBus


def make_app(seed: int = 2026, ai_enabled: bool = False):
    bus = InMemoryEventBus()
    clock = FakeClock()
    world = World(seed=seed, bus=bus, clock=clock)
    stream = EventStreamService(clock, bus)
    stream.bind_to_bus(bus)
    command = CommandService(bus)
    pathfinding = PathfindingService(bus)
    decision = DecisionService(bus)
    retrieval = RetrievalService(bus)
    uc = UseCases(world, bus, stream, command, pathfinding, decision, retrieval, clock)
    uc.ai_enabled = ai_enabled
    uc.new_map_each_match = False       # 测试固定地图，保证结果可复现
    world.deterministic_rounds = True   # 每回合换图使用递增 seed，结果可复现
    return dict(bus=bus, clock=clock, world=world, stream=stream,
                command=command, pathfinding=pathfinding, decision=decision,
                retrieval=retrieval, uc=uc)


def open_pair(world):
    """找一对相邻且无墙的格子（确定性对射场景）。"""
    arena = world.arena
    for y in range(world.map.height):
        for x in range(world.map.width - 1):
            if arena.passable((x, y), (x + 1, y)):
                return (x, y), (x + 1, y)
    raise AssertionError("迷宫没有通路")


def wall_right_cell(world):
    """找一个右侧紧贴墙的格子（用于验证子弹反弹后打死自己）。"""
    for y in range(world.map.height):
        for x in range(world.map.width - 1):
            if not world.arena.passable((x, y), (x + 1, y)):
                return (x, y)
    raise AssertionError("没有贴墙壁的格子")


class E2ETests(unittest.TestCase):
    # E2E-1：命令驱动完整闭环（生成 → 开火 → 一击必杀 → 计分 → 复活）
    def test_e2e_01_one_hit_kill_closed_loop(self):
        a = make_app()
        uc, bus, world = a["uc"], a["bus"], a["world"]
        p_pos, e_pos = open_pair(world)
        uc.execute(f"spawn 1 player {p_pos[0]},{p_pos[1]}; "
                   f"spawn 1 enemy {e_pos[0]},{e_pos[1]}")
        player = world.tanks_of_team("player")[0]
        enemy = world.tanks_of_team("enemy")[0]
        self.assertEqual((player.pos, enemy.pos), (p_pos, e_pos))
        self.assertTrue(player.human)

        uc.execute(f"fire {player.id} {enemy.id}")
        uc.tick_seconds(0.6)
        types = bus.types()
        for ev in (Ev.COMMAND_PARSED, Ev.COMMAND_SCHEDULED, Ev.TANK_FIRED,
                   Ev.DAMAGE_APPLIED, Ev.TANK_DIED, Ev.EVENT_RECORDED,
                   Ev.WINDOW_UPDATED):
            self.assertIn(ev, types)
        self.assertFalse(enemy.alive)                      # 一击必杀
        self.assertEqual(world.scores["player"], 1)
        self.assertGreaterEqual(a["stream"].damage_in_last(3.0, enemy.id), 100)

        # 1 秒后进入下一回合：换新地图、双方在新图重开、比分保留、滑动窗口清除
        old_seed = world.seed
        uc.tick_seconds(1.2)
        self.assertTrue(enemy.alive)
        self.assertTrue(player.alive)
        self.assertEqual(enemy.ammo, 5)
        self.assertEqual(world.round_no, 2)
        self.assertNotEqual(world.seed, old_seed)
        self.assertEqual(world.scores["player"], 1)
        self.assertEqual(a["stream"].damage_in_last(3.0, enemy.id), 0)
        respawns = [e for e in bus.event_log()
                    if e.type == Ev.TANK_SPAWNED and e.payload.get("respawn")]
        self.assertTrue(respawns)
        self.assertIn(Ev.ROUND_STARTED, bus.types())

    # E2E-1b：反弹子弹可以打死自己（不计分）
    def test_e2e_01b_own_ricochet_can_kill_self(self):
        a = make_app()
        uc, world, bus = a["uc"], a["world"], a["bus"]
        cell = wall_right_cell(world)
        uc.execute(f"spawn 1 player {cell[0]},{cell[1]}")
        player = world.tanks_of_team("player")[0]
        self.assertTrue(world.fire_toward(player.id, (player.x + 200, player.y)))
        uc.tick_seconds(0.6)
        self.assertFalse(player.alive)                    # 反弹回来打死自己
        self.assertEqual(world.scores, {"player": 0, "enemy": 0})
        dies = [e for e in bus.event_log() if e.type == Ev.TANK_DIED]
        self.assertTrue(dies and dies[-1].payload.get("self_kill"))
        self.assertEqual(world.stats["self_kills"]["player"], 1)

    # E2E-2：威胁/炮弹来袭 → M1 窗口 → 黑板威胁 HIGH → M3 撤退 → M4 A*
    def test_e2e_02_threat_retreat_and_replan(self):
        a = make_app()
        uc, world, decision = a["uc"], a["world"], a["decision"]
        p_pos, e_pos = open_pair(world)
        uc.execute(f"spawn 1 player {p_pos[0]},{p_pos[1]}; "
                   f"spawn 1 enemy {e_pos[0]},{e_pos[1]}")
        player = world.tanks_of_team("player")[0]
        enemy = world.tanks_of_team("enemy")[0]

        # ai force threat HIGH 强制威胁等级 → 行为树走危险撤退
        uc.execute(f"ai force threat HIGH {enemy.id}")
        uc.execute(f"ai think {enemy.id}")
        intent = uc.ai.last_intent[enemy.id]
        trace = " ".join(decision.trace())
        self.assertEqual(intent.kind, "retreat")
        self.assertIn("危险撤退", trace)
        self.assertIn("retreat", trace)
        path = uc.ai.last_path[enemy.id]
        self.assertTrue(path.found)
        self.assertGreater(path.expanded, 0)
        self.assertTrue(any(e.type == Ev.PATH_COMPUTED and e.payload.get("source") == "command"
                            for e in a["bus"].event_log()))

        # ai clear threat 后恢复攻击/追击
        uc.execute(f"ai clear threat {enemy.id}")
        uc.execute(f"ai think {enemy.id}")
        self.assertIn(uc.ai.last_intent[enemy.id].kind, ("attack", "chase"))

        # 弹道预测：玩家朝敌人开火，但尚未结算 → 感知 bullet_danger=True → 撤退
        uc.ai.blackboards[enemy.id].forced_threat = None
        self.assertTrue(world.fire(player.id, enemy.id))
        uc.execute(f"ai think {enemy.id}")
        bb = uc.ai.blackboards[enemy.id]
        self.assertTrue(bb.bullet_danger)
        self.assertEqual(uc.ai.last_intent[enemy.id].kind, "retreat")

    # E2E-3：M2 推荐排序 + M3 0-1 背包 DP 与暴力枚举一致 + 命令/事件可观察
    def test_e2e_03_retrieval_and_knapsack(self):
        a = make_app()
        uc, retrieval, decision = a["uc"], a["retrieval"], a["decision"]
        items = supply_demo_items()
        ranked = retrieval.recommend_items(items, 3)
        ratios = [i.value / max(1, i.weight) for i in ranked]
        self.assertEqual(ratios, sorted(ratios, reverse=True))

        plan = decision.optimize_bag(items, 6)
        best = 0
        for r in range(len(items) + 1):
            for combo in itertools.combinations(items, r):
                if sum(i.weight for i in combo) <= 6:
                    best = max(best, sum(i.value for i in combo))
        self.assertEqual(plan.value, best)
        self.assertEqual(sum(i.weight for i in plan.chosen), plan.chosen_weight)
        self.assertLessEqual(plan.chosen_weight, 6)

        out = uc.execute("bag optimize")
        self.assertIn("BAG", "\n".join(out))
        self.assertIn(Ev.BAG_OPTIMIZED, a["bus"].types())
        self.assertIn("bag", uc.last_report)
        self.assertEqual(uc.last_report["bag"].value, best)

    # E2E-4：三算法对比 + 贪心调度 + Trie 补全 + 回放 + 哈希查询 + 未知命令
    def test_e2e_04_pathfinding_schedule_trie(self):
        a = make_app()
        uc, world, command = a["uc"], a["world"], a["command"]
        results = a["pathfinding"].compare(world.map, (1, 1), (COLS - 2, ROWS - 2), rounds=3)
        self.assertEqual([r.algorithm for r in results], ["bfs", "dijkstra", "astar"])
        self.assertTrue(all(r.found for r in results))
        bfs, dij, astar = results
        self.assertAlmostEqual(dij.cost, astar.cost)
        self.assertLessEqual(astar.expanded, dij.expanded)
        self.assertLessEqual(astar.expanded, bfs.expanded)
        self.assertIn(Ev.ALGO_COMPARED, a["bus"].types())

        # 批量命令：spawn(5) 先于 fire(4)，replay(1) 最后
        uc.execute(f"spawn 1 player 1,1; spawn 1 enemy {COLS - 2},{ROWS - 2}; "
                   "fire tank_1 tank_2; replay last 4")
        sched = [e for e in a["bus"].event_log() if e.type == Ev.COMMAND_SCHEDULED][-1]
        order = sched.payload["order"]
        self.assertEqual(order[:2], ["spawn", "spawn"])
        self.assertEqual(order[2], "fire")
        self.assertEqual(order[-1], "replay")
        self.assertIn(Ev.TANK_FIRED, a["bus"].types())
        replay_lines = uc.execute("replay last 3")
        self.assertIn("REPLAY", "\n".join(replay_lines))

        # 鼠标指针寻路（point 模式）：终点是离指针最近的可通行点，而不是远处投影点
        player = world.tank("tank_1")
        target_cell = None
        for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1)):
            cand = (1 + dx, 1 + dy)
            if world.arena.passable((1, 1), cand):
                target_cell = cand
                break
        self.assertIsNotNone(target_cell)
        tx, ty = world.arena.cell_center(*target_cell)
        uc.execute(f"navigate {player.id} {tx:.1f} {ty:.1f} point")
        nav = uc.last_report.get("nav")
        self.assertTrue(nav is not None and nav.found and nav.path)
        end = nav.path[-1]
        self.assertLess(math.hypot(end[0] - tx, end[1] - ty), 3.0)

        # 车头与炮口始终指向鼠标指针方向（转向后两者同向）
        uc.tick_seconds(0.35)
        desired = math.atan2(ty - player.y, tx - player.x)
        diff = (desired - player.heading + math.pi) % (2 * math.pi) - math.pi
        self.assertLess(abs(diff), 0.06)
        self.assertAlmostEqual(player.angle, player.heading, places=6)

        # 指针移出窗口/场地外（超远坐标）：目标不能穿墙，截在直线第一道墙之前
        uc.execute(f"navigate {player.id} 9999 9999 point")
        nav_far = uc.last_report.get("nav")
        self.assertTrue(nav_far is not None and nav_far.found and nav_far.path)
        end_far = nav_far.path[-1]
        self.assertTrue(0 <= end_far[0] <= world.map.width * 72
                        and 0 <= end_far[1] <= world.map.height * 72)
        self.assertIsNone(world.arena.first_wall_hit(
            player.x, player.y, end_far[0], end_far[1]))   # 终点与坦克之间无墙

        # 指针在墙另一侧：目标点设在第一道墙之前，不穿墙也不绕到墙后
        px, py = player.x, player.y
        far_cursor = None
        hit_dist = 0.0
        for gy in range(ROWS):
            for gx in range(COLS):
                cx, cy = world.arena.cell_center(gx, gy)
                d = math.hypot(cx - px, cy - py)
                if d < 100.0:
                    continue
                t = world.arena.first_wall_hit(px, py, cx, cy)
                if t is not None and 0.0 < t < 1.0:
                    far_cursor = (cx, cy)
                    hit_dist = t * d
                    break
            if far_cursor is not None:
                break
        self.assertIsNotNone(far_cursor)
        uc.execute(f"navigate {player.id} {far_cursor[0]:.1f} {far_cursor[1]:.1f} point")
        nav_wall = uc.last_report.get("nav")
        self.assertTrue(nav_wall is not None and nav_wall.found and nav_wall.path)
        end_wall = nav_wall.path[-1]
        end_d = math.hypot(end_wall[0] - px, end_wall[1] - py)
        self.assertLess(end_d, hit_dist)                   # 目标在穿过第一道墙之前
        self.assertGreater(end_d, 10.0)
        self.assertIsNone(world.arena.first_wall_hit(
            px, py, end_wall[0], end_wall[1]))             # 终点与坦克之间无墙

        # 哈希查询 & Top-K 命令
        find_out = "\n".join(uc.execute("find tank_1"))
        self.assertIn("FIND tank_1: hit", find_out)
        uc.execute("threat topk 3 heap")
        self.assertIn("topk", uc.last_report)
        self.assertIn(Ev.THREAT_RANKED, a["bus"].types())

        # Trie 前缀补全 & 别名 & 未知命令提示
        self.assertIn("plan", command.complete("pl"))
        self.assertIsNotNone(command.parse("p astar 1,1 2,2"))
        self.assertIsNone(command.parse("nosuchcmd"))
        unknown = uc.execute("nosuchcmd")
        self.assertIn("unknown", "\n".join(unknown))

    # E2E-5：AI 安全开火不自杀 + 动态难度 + 无限对局胜场累计/重置
    def test_e2e_05_ai_safe_fire_difficulty_infinite_match(self):
        a = make_app(seed=2026, ai_enabled=True)
        uc, world, bus = a["uc"], a["world"], a["bus"]
        uc.start_match()
        self.assertEqual(len(world.tanks), 3)              # 1 玩家 + 2 AI
        self.assertEqual(sum(1 for t in world.tanks.values() if t.human), 1)
        self.assertEqual({t.team for t in world.tanks.values() if not t.human},
                         {"enemy", "enemy2"})              # 两名 AI 独立队伍，可互攻

        # 25 秒仿真（玩家静止）：AI 应开火并命中，但绝不能自弹自伤
        uc.tick_seconds(25.0)
        self.assertGreater(world.stats["shots"]["enemy"], 0)
        self.assertGreater(world.stats["hits"]["enemy"], 0)
        self.assertEqual(world.stats["self_kills"]["enemy"], 0)
        self.assertIn(Ev.TANK_FIRED, bus.types())

        # 动态难度：玩家领先 → AI 强度上升并发布事件
        world.scores["player"] = 3
        world.scores["enemy"] = 0
        world.scores["enemy2"] = 0
        for _ in range(30):
            uc.tick(1 / 60)
        self.assertGreater(uc.difficulty, 1.05)
        self.assertIn(Ev.DIFFICULTY_CHANGED, bus.types())

        # 无限对局：淘汰到只剩最后 1 辆才换图，胜场超过 5 仍继续累计、永不终局冻结
        world.scores = {"player": 4, "enemy": 0, "enemy2": 0}
        player = next(t for t in world.tanks.values() if t.human)
        enemies = [t for t in world.tanks.values() if not t.human]
        world.apply_hit(enemies[0], source_id=player.id)   # 淘汰第一名 AI：本局继续
        self.assertFalse(world.round_resetting)
        self.assertEqual(world.scores["player"], 4)
        world.apply_hit(enemies[1], source_id=player.id)   # 只剩玩家 → 第 5 胜
        self.assertTrue(world.round_resetting)
        self.assertEqual(world.scores["player"], 5)
        seed5 = world.seed
        uc.tick_seconds(1.2)
        self.assertNotEqual(world.seed, seed5)             # 换新地图进入下一回合
        self.assertTrue(all(t.alive for t in world.tanks.values()))
        self.assertEqual(world.scores["player"], 5)        # 比分保留
        for e in enemies:
            world.apply_hit(e, source_id=player.id)        # 第 6 胜继续计数
        self.assertEqual(world.scores["player"], 6)
        seed6 = world.seed
        uc.tick_seconds(1.2)
        self.assertNotEqual(world.seed, seed6)
        self.assertEqual(world.scores["player"], 6)
        self.assertTrue(all(t.alive and t.ammo == 5 for t in world.tanks.values()))

        # reset 命令：胜场/回合清零并重新开新地图，三辆坦克满状态
        uc.execute("reset")
        self.assertEqual(world.scores, {"player": 0, "enemy": 0})
        self.assertEqual(world.round_no, 1)
        self.assertEqual(len(world.tanks), 3)
        self.assertTrue(all(t.alive and t.ammo == 5 for t in world.tanks.values()))

    # E2E-6：双人模式（P1 鼠标 / P2 A/D 原地转向 + W/S 进退 + J，无 AI）
    def test_e2e_06_versus_mode_mouse_and_tank_controls_no_ai(self):
        a = make_app(seed=2026, ai_enabled=True)
        uc, world = a["uc"], a["world"]
        uc.start_match(mode="versus")
        self.assertEqual(uc.mode, "versus")
        humans = [t for t in world.tanks.values() if t.human]
        self.assertEqual(len(humans), 2)                  # 两名玩家均为人类操作
        p1 = next(t for t in humans if t.team == "player")
        p2 = next(t for t in humans if t.team == "enemy")
        self.assertEqual(uc.wasd_tank_id, p2.id)
        self.assertEqual(uc.difficulty, 1.0)

        # 无 AI：不给 P2 输入时 1.2 秒内不走也不开火（即使 ai_enabled=True）
        pos0 = (p2.x, p2.y)
        shots0 = world.stats["shots"]["enemy"]
        uc.tick_seconds(1.2)
        self.assertEqual((p2.x, p2.y), pos0)
        self.assertEqual(world.stats["shots"]["enemy"], shots0)

        # P2：D 顺时针 / A 逆时针原地旋转（车头/炮口同向，位置不变）
        h0 = p2.heading
        uc.set_manual_input(p2.id, 1.0, 0.0, False)
        uc.tick_seconds(0.2)
        self.assertGreater(p2.heading, h0)
        self.assertAlmostEqual(p2.angle, p2.heading, places=9)
        self.assertEqual((p2.x, p2.y), pos0)
        h1 = p2.heading
        uc.set_manual_input(p2.id, -1.0, 0.0, False)
        uc.tick_seconds(0.2)
        self.assertLess(p2.heading, h1)
        self.assertAlmostEqual(p2.angle, p2.heading, places=9)

        # P2：W 沿车头前进、S 沿车头反方向后退（车头朝向不变）
        ox, oy = 0.0, 0.0
        for nx, ny in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nb = (p2.pos[0] + nx, p2.pos[1] + ny)
            if (0 <= nb[0] < world.map.width and 0 <= nb[1] < world.map.height
                    and world.arena.passable(p2.pos, nb)):
                ox, oy = float(nx), float(ny)
                break
        self.assertTrue(ox or oy)
        desired = math.atan2(oy, ox)
        p2.heading = p2.angle = p2.move_heading = desired
        x0, y0 = p2.x, p2.y
        uc.set_manual_input(p2.id, 0.0, 1.0, False)
        uc.tick_seconds(0.2)
        self.assertGreater((p2.x - x0) * ox + (p2.y - y0) * oy, 1.0)
        self.assertAlmostEqual(p2.heading, desired, places=6)
        x1, y1 = p2.x, p2.y
        uc.set_manual_input(p2.id, 0.0, -1.0, False)
        uc.tick_seconds(0.2)
        self.assertLess((p2.x - x1) * ox + (p2.y - y1) * oy, -1.0)
        self.assertAlmostEqual(p2.heading, desired, places=6)

        # P2：J 沿车头方向开火
        uc.set_manual_input(p2.id, 0.0, 0.0, True)
        uc.tick_seconds(0.1)
        self.assertEqual(world.stats["shots"]["enemy"], shots0 + 1)
        self.assertTrue(any(b.owner_id == p2.id for b in world.bullets))

        # P1：鼠标方式（指针朝向 + 点击开火）保持不变
        uc.set_manual_input(p2.id, 0.0, 0.0, False)
        uc.set_aim(p1.id, p1.x + 120.0, p1.y)
        uc.tick_seconds(0.3)
        p1_diff = (0.0 - p1.heading + math.pi) % (2 * math.pi) - math.pi
        self.assertLess(abs(p1_diff), 0.05)
        self.assertAlmostEqual(p1.angle, p1.heading, places=6)
        shots_p1 = world.stats["shots"]["player"]
        uc.execute(f"firepoint {p1.id} {p1.x + 100:.1f} {p1.y:.1f}")
        self.assertEqual(world.stats["shots"]["player"], shots_p1 + 1)

        # 击毁 → 换新地图仍保持双人模式，双方重新存活
        world.apply_hit(p2, source_id=p1.id)
        seed0 = world.seed
        uc.tick_seconds(1.2)
        self.assertEqual(uc.mode, "versus")
        self.assertNotEqual(world.seed, seed0)
        self.assertTrue(all(t.alive and t.human for t in world.tanks.values()))
        self.assertEqual(world.scores["player"], 1)
        # reset 保持双人模式
        uc.execute("reset")
        self.assertEqual(uc.mode, "versus")
        self.assertEqual(len([t for t in world.tanks.values() if t.human]), 2)


if __name__ == "__main__":
    unittest.main()
