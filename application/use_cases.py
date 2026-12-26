"""应用用例：把命令翻译成领域服务调用，并驱动对局 tick（AI / 难度 / 输入）。

不实现任何算法本身：算法全部位于 domain/algorithms，事件通信走 EventBus。
对局规则：单人=1 玩家 vs 2 AI（AI 之间可互相攻击），双人=2 玩家；一击必杀并淘汰出本局，只剩最后 1 辆存活坦克才结束本局并换图；子弹镜面反弹且可反弹自伤，AI 仅在弹道安全命中时开火。
"""
from __future__ import annotations

import math
import random
import time

from domain.algorithms.m1_stream import EventStreamService
from domain.algorithms.m2_retrieval import RetrievalService, threat_score
from domain.algorithms.m3_decision import DecisionService, knapsack, supply_demo_items
from domain.algorithms.m4_pathfinding import PathfindingService
from domain.algorithms.m5_command import CommandService, help_text
from domain.arena import COLS, ROWS, TANK_CLEARANCE
from domain.blackboard import Blackboard
from domain.events import DomainEvent, Ev
from domain.model import BAG_CAPACITY, TANK_SPEED, Command, PathOptions
from domain.services.ai_controller import AIController
from domain.services.perception import PerceptionService
from domain.world import World

AI_BASE_INTERVAL = 0.90     # AI 行为树/寻路决策间隔（秒）
AI_BASE_COOLDOWN = 1.00     # AI 开火冷却（秒）：避免连续喷射，留出瞄准与安全判定时间
AI_BEAM_MISS_CHANCE = 0.50  # AI 发射穿墙光束打偏概率
AI_BEAM_MISS_ANGLE = (0.25, 0.45)  # 打偏角度范围（弧度，约 14°~26°）


class UseCases:
    def __init__(self, world: World, bus, stream: EventStreamService,
                 command: CommandService, pathfinding: PathfindingService,
                 decision: DecisionService, retrieval: RetrievalService,
                 clock):
        self.world = world
        self.bus = bus
        self.stream = stream
        self.command = command
        self.pathfinding = pathfinding
        self.decision = decision
        self.retrieval = retrieval
        self.clock = clock
        perception = PerceptionService(world, stream, retrieval)
        self.ai = AIController(world, perception, decision, pathfinding)
        self.retrieval.index(list(world.tanks.values()))

        self.last_report: dict[str, object] = {}
        self.last_agent_report: dict[str, dict] = {}
        self.cmd_output: list[str] = []
        self.ai_enabled = True
        self.ai_interval = AI_BASE_INTERVAL
        self.drive_speed = TANK_SPEED   # 坦克行驶速度（像素/秒，导弹速度与其一致）
        self.nav_algo = "astar"
        self.player_path: dict[str, object] = {}
        self.aim_points: dict[str, tuple[float, float]] = {}
        self.last_nav_goal = None         # 当前鼠标导航目标（粗格），用于实时三算法对比   # 鼠标指针世界坐标（车头/炮口朝向目标）
        self.new_map_each_match = True   # 每局重开自动随机生成新地图（测试可关掉保持确定性）
        self.mode = "single"             # "single"=单人鼠标 vs 2 AI（AI 互攻）；"versus"=双人：P1 鼠标 / P2 A/D 转向 + W/S 前进后退 + J，无 AI
        self.wasd_tank_id: str | None = None
        self.manual_inputs: dict[str, tuple[float, float, bool]] = {}
        self.difficulty = 1.0
        self._emitted_difficulty = 1.0
        self._think_acc: dict[str, float] = {}
        self.ai_missile_paths: dict[str, object] = {}
        self._ai_missile_nav_acc: dict[str, float] = {}
        self._ai_stall: dict[str, float] = {}
        self._ai_last_pos: dict[str, tuple[float, float]] = {}
        self._move_history: list[dict] = []

        self.bus.subscribe(Ev.TANK_SPAWNED, self._on_tank_spawned)
        self.bus.subscribe(Ev.TANK_DIED, self._on_tank_died)
        self.bus.subscribe(Ev.ROUND_STARTED, self._on_round_started)

    # ---- 对局生命周期 ----
    def start_match(self, new_map: bool | None = None,
                    mode: str | None = None) -> None:
        """开始新一局；默认重开时随机生成新地图（首局沿用 World 初始随机 seed）。

        mode="single"：单人模式（P1 鼠标 vs 2 个 AI，AI 之间也可互相攻击）；
        mode="versus"：双人模式（P1 鼠标 / P2 A、D 原地转向 + W、S 前进后退 + J 开火，无 AI）。不传 mode 则沿用当前模式。
        """
        if mode in ("single", "versus"):
            self.mode = mode
        if new_map is None:
            new_map = self.new_map_each_match and bool(self.world.tanks)
        if new_map:
            self.world.regenerate()
        else:
            self.world.reset_state()
        self.retrieval.clear()
        self.ai.blackboards.clear()
        self.ai.last_path.clear()
        self.ai.last_intent.clear()
        self.player_path.clear()
        self.aim_points.clear()
        self.last_nav_goal = None
        self.manual_inputs.clear()
        self._think_acc.clear()
        self.ai_missile_paths.clear()
        self._ai_missile_nav_acc.clear()
        self._ai_stall.clear()
        self._ai_last_pos.clear()
        self._move_history.clear()
        self.last_agent_report.clear()
        self.last_report.clear()

        versus = (self.mode == "versus")
        player = self.world.add_tank("player", human=True)
        enemy = self.world.add_tank(
            "enemy", pos=self.world.pick_spawn_tile(away_from=[player.pos], min_dist=4),
            human=versus)
        spawned = [player, enemy]
        if not versus:
            enemy.fire_cd = 1.0         # 单人模式开局给玩家一点反应时间
            # 第二名 AI 使用独立队伍：三辆坦克互为敌人，AI 既打玩家也互相攻击
            enemy2 = self.world.add_tank(
                "enemy2",
                pos=self.world.pick_spawn_tile(
                    away_from=[player.pos, enemy.pos], min_dist=4),
                human=False)
            enemy2.fire_cd = 1.0
            spawned.append(enemy2)
        self.wasd_tank_id = enemy.id if versus else None
        for tank in spawned:
            self.retrieval.index([tank])
        self.world.spawn_pickups()
        self._update_difficulty(0.0, force=True)

    def tick_seconds(self, seconds: float, step: float = 1.0 / 60.0) -> None:
        """把时间细分成小步推进（CLI / 测试用）。"""
        remaining = max(0.0, float(seconds))
        while remaining > 1e-9:
            dt = min(step, remaining)
            self.tick(dt)
            remaining -= dt

    def tick(self, dt: float) -> None:
        """主循环每帧调用：玩家寻路驾驶 → AI 决策/驾驶/开火 → 子弹与淘汰/换图。"""
        dt = min(max(dt, 0.0), 0.1)
        if dt <= 0:
            return
        if self.world.round_resetting:
            # 1 秒换图过渡：冻结操作，只推进倒计时；到点 World 会自动生成新地图
            self.world.step_bullets(dt)
            return

        self.world.check_pickups()
        missile = self._controlled_missile()

        # 0) 指针朝向：车头与炮口一起平滑转向鼠标指针方向（带炮口碰撞，不穿墙）
        # 遥控导弹期间：坦克停在原地，鼠标改为控制导弹飞行方向
        if missile is not None:
            self.player_path.clear()
        for pid, aim in ({} if missile is not None else self.aim_points.items()):
            tank = self.world.tank(pid)
            if not tank or not tank.alive:
                continue
            desired = math.atan2(aim[1] - tank.y, aim[0] - tank.x)
            self.world.rotate_toward(pid, desired, dt, turn_rate=16.0)
            tank.angle = tank.heading
            if pid not in self.player_path:
                tank.move_heading = tank.heading   # 静止时转向后，起步朝当前车头方向

        # 1) 玩家（及 CLI navigate 操控的坦克）沿 A* 路径行驶；车头/炮口保持面向指针
        for pid, path in list(self.player_path.items()):
            tank = self.world.tank(pid)
            if not tank or not tank.alive:
                self.player_path.pop(pid, None)
                continue
            if getattr(path, "found", False) and path.path:
                consumed = self.world.drive_pursuit(
                    pid, path.path, dt, speed=self.drive_speed,
                    lookahead=56.0, turn_rate=3.6, free_facing=True)
                if consumed > 0:
                    path.path = path.path[consumed:]
                    if not path.path:
                        self.player_path.pop(pid, None)

        # 2) 双人模式：P2 A/D 原地转向 + W/S 前进后退 + J 沿车头开火（无 AI）
        if self.mode == "versus":
            self._tick_manual_wasd(dt)

        # 3) 单人模式：动态难度 + AI 智能体
        if self.mode == "single":
            self._update_difficulty(dt)
            if self.ai_enabled:
                self._tick_agents(dt)

        # 4) 子弹 / 遥控导弹推进与命中 / 本局结束判定
        self.world.step_bullets(dt)
        if not self.world.round_resetting:
            self.world.step_missiles(dt)
        self._refresh_threat_view()

    def _refresh_threat_view(self) -> None:
        """每帧实时刷新侧栏三算法对比、Top-K 与 0-1 背包 DP，无需按键触发。"""
        self.last_report["bag"] = knapsack(supply_demo_items(), BAG_CAPACITY)
        if self.last_nav_goal is not None:
            me = next((t for t in self.world.tanks.values()
                       if t.human and t.alive), None)
            if me is not None:
                self.last_report["compare"] = self.pathfinding.compare(
                    self.world.map, me.pos, self.last_nav_goal,
                    rounds=1, emit=False)
        tanks = [t for t in self.world.tanks.values() if t.alive]
        if not tanks:
            return
        origin = next((t for t in tanks if t.human),
                      next((t for t in tanks if t.team == "player"), tanks[0]))
        foes = [t for t in tanks if t.team != origin.team]
        if not foes:
            return
        method = self.last_report.get("topk_method", "heap")
        result = self.retrieval.top_k(
            foes, 3, lambda t: threat_score(t, origin), method)
        self.last_report["topk"] = (result, method)

    # ---- 双人模式：P2 坦克式输入 ----
    def set_manual_input(self, tank_id: str, turn: float, throttle: float,
                         firing: bool) -> None:
        """由表现层每帧写入 P2 的 A/D 转向、W/S 油门与 J 开火按键状态。"""
        self.manual_inputs[tank_id] = (float(turn), float(throttle), bool(firing))

    def _tick_manual_wasd(self, dt: float) -> None:
        tid = self.wasd_tank_id
        if not tid:
            return
        tank = self.world.tank(tid)
        if not tank or not tank.alive:
            return
        turn, throttle, firing = self.manual_inputs.get(tid, (0.0, 0.0, False))
        if turn or throttle:
            self.world.drive_manual(tid, turn, throttle, dt, speed=self.drive_speed)
        if firing and tank.fire_cd <= 0 and self.world.can_fire(tid)[0]:
            self.world.fire_along(tid, tank.heading)

    def _difficulty_target(self) -> float:
        """动态难度：玩家领先 → AI 更强；AI 领先 → AI 放缓（橡皮筋平衡）。"""
        if self.mode == "versus":
            return 1.0
        ai_score = (self.world.scores.get("enemy", 0)
                    + self.world.scores.get("enemy2", 0))
        diff = self.world.scores.get("player", 0) - ai_score
        if diff > 0:
            return min(1.40, 1.0 + 0.13 * diff)
        if diff < 0:
            return max(0.75, 1.0 + 0.09 * diff)
        return 1.0

    def _update_difficulty(self, dt: float, force: bool = False) -> None:
        target = self._difficulty_target()
        if force:
            self.difficulty = target
        else:
            self.difficulty += (target - self.difficulty) * min(1.0, dt * 2.5)
        q = round(self.difficulty, 2)
        if force or abs(q - self._emitted_difficulty) >= 0.01:
            self._emitted_difficulty = q
            scores = self.world.scores
            ai_score = scores.get("enemy", 0) + scores.get("enemy2", 0)
            leader = ("player" if scores.get("player", 0) > ai_score
                      else "enemy" if ai_score > scores.get("player", 0)
                      else "tied")
            self.bus.publish(DomainEvent(Ev.DIFFICULTY_CHANGED, "ai", {
                "factor": q, "target": round(target, 2), "leader": leader,
                "scores": dict(scores),
            }))

    def _tick_agents(self, dt: float) -> None:
        factor = self.difficulty
        interval = self.ai_interval / max(0.6, factor)
        speed = self.drive_speed * min(1.12, 0.80 + 0.20 * factor)
        cooldown = AI_BASE_COOLDOWN / max(0.65, factor)
        # AI 遥控导弹：坦克停在原地，导弹用 A* 精细图寻路到最近敌人（与 AI 坦克同理）
        live_missiles = {m.id for m in self.world.missiles}
        self.ai_missile_paths = {k: v for k, v in self.ai_missile_paths.items()
                                 if k in live_missiles}
        self._ai_missile_nav_acc = {k: v for k, v in self._ai_missile_nav_acc.items()
                                    if k in live_missiles}
        ai_missile_owners: set[str] = set()
        for m in self.world.missiles:
            owner = self.world.tank(m.owner_id)
            if not owner or owner.human or not owner.alive:
                continue
            ai_missile_owners.add(owner.id)
            if m.bounce_lock > 0:
                continue                    # 反弹后先飞离墙面，暂不导航覆盖
            enemies = [t for t in self.world.tanks.values()
                       if t.alive and t.team != owner.team]
            if not enemies:
                continue
            tgt = min(enemies, key=lambda t: math.hypot(
                t.x - m.x, t.y - m.y))
            self._ai_missile_nav_acc[m.id] = (
                self._ai_missile_nav_acc.get(m.id, 0.0) + dt)
            if (self._ai_missile_nav_acc[m.id] >= 0.25
                    or m.id not in self.ai_missile_paths):
                self._ai_missile_nav_acc[m.id] = 0.0
                self.ai_missile_paths[m.id] = self.pathfinding.plan_points(
                    self.nav_algo, self.world.fine_graph,
                    (m.x, m.y), (tgt.x, tgt.y),
                    source="ai_missile", owner=m.id)
            path = self.ai_missile_paths.get(m.id)
            if path is None or not getattr(path, "found", False):
                # 无可用路径时退回到朝目标直飞
                m.heading = math.atan2(tgt.y - m.y, tgt.x - m.x)
                continue
            pts = getattr(path, "path", None) or []
            while pts and math.hypot(pts[0][0] - m.x, pts[0][1] - m.y) < 12.0:
                pts.pop(0)
            if pts:
                m.heading = math.atan2(pts[0][1] - m.y, pts[0][0] - m.x)
        for tank in list(self.world.tanks.values()):
            if tank.human or not tank.alive:
                continue
            tid = tank.id
            if tid in ai_missile_owners:
                continue                    # 发射导弹后 AI 坦克停在原地
            # 停滞看门狗：连续 0.6s 几乎未移动则强制重决策/脱困
            last_pos = self._ai_last_pos.get(tid)
            moved = last_pos is None or math.hypot(
                tank.x - last_pos[0], tank.y - last_pos[1]) > 0.5
            self._ai_last_pos[tid] = (tank.x, tank.y)
            self._ai_stall[tid] = (0.0 if moved
                                   else self._ai_stall.get(tid, 0.0) + dt)
            if self._ai_stall[tid] >= 0.6:
                self._ai_stall[tid] = 0.0
                self._unstuck_ai(tid)
            self._think_acc.setdefault(tid, 0.0)
            # 原目标被淘汰，或旧路径为空/不可达：下帧立即重思考，避免停在原地
            prev = self.ai.last_intent.get(tid)
            if prev and prev.target_id:
                tgt = self.world.tank(prev.target_id)
                if not tgt or not tgt.alive:
                    self._think_acc[tid] = interval
            cur_path = self.ai.last_path.get(tid)
            if (cur_path is None or not getattr(cur_path, "found", False)
                    or not getattr(cur_path, "path", None)):
                self._think_acc[tid] = interval
            self._think_acc[tid] += dt
            if self._think_acc[tid] >= interval:
                self._think_acc[tid] = 0.0
                intent, path = self.ai.think(tid, "astar", source="ai_tick")
                self.last_agent_report[tid] = {
                    "intent": intent.kind, "target": intent.target_id,
                    "trace": self.decision.trace(),
                    "expanded": path.expanded if path else 0,
                    "cost": path.cost if path else 0.0,
                    "found": bool(path and path.found),
                }
            # 沿 A* 路径纯追踪行驶
            path = self.ai.last_path.get(tid)
            if path and path.found and path.path:
                consumed = self.world.drive_pursuit(
                    tid, path.path, dt, speed=speed, lookahead=52.0,
                    turn_rate=3.2 + 0.8 * factor)
                if consumed > 0:
                    path.path = path.path[consumed:]
            # 持有道具时优先使用：穿墙光束（无需干净直线）/ 遥控导弹（发射后接管导弹）
            if tank.carry and tank.fire_cd <= 0:
                foes = [t for t in self.world.tanks.values()
                        if t.alive and t.team != tank.team]
                if foes:
                    tgt = min(foes, key=lambda t: math.hypot(
                        t.x - tank.x, t.y - tank.y))
                    ang = math.atan2(tgt.y - tank.y, tgt.x - tank.x)
                    if tank.carry == "pierce_beam":
                        if random.random() < AI_BEAM_MISS_CHANCE:
                            # AI 光束有 50% 概率打偏，-player 不受影响
                            ang += random.choice((-1, 1)) * random.uniform(*AI_BEAM_MISS_ANGLE)
                        self.world.fire_pierce_beam(tid, ang)
                        continue
                    if (tank.carry == "remote_missile"
                            and not any(m.owner_id == tid for m in self.world.missiles)):
                        self.world.launch_missile(tid, ang)
                        continue
            # 炮口 = 车头方向（无独立炮塔旋转）：只有车头正对敌人且弹道安全才开火
            intent = self.ai.last_intent.get(tid)
            target = None
            if intent and intent.kind in ("attack", "chase") and intent.target_id:
                tgt = self.world.tank(intent.target_id)
                if tgt and tgt.alive:
                    target = tgt
            if target is None and intent and intent.kind in ("attack", "chase"):
                # 意图目标已淘汰：立即改选最近的存活敌人，不等下一次行为树决策
                candidates = [t for t in self.world.tanks.values()
                              if t.alive and t.team != tank.team]
                if candidates:
                    target = min(candidates, key=lambda t: math.hypot(
                        t.x - tank.x, t.y - tank.y))
            if target is not None:
                dist_px = math.hypot(target.x - tank.x, target.y - tank.y)
                if dist_px < 640 and self.world.can_fire(tid)[0]:
                    # 安全开火三重门：
                    # 1) 自己在场炮弹都结算完（不连发、不补刀，避免目标死后炮弹反弹自伤）
                    # 2) 弹道模拟确认是「不碰墙直接命中敌人」的干净直线球
                    own_bullets = any(b.owner_id == tid for b in self.world.bullets)
                    if not own_bullets:
                        if dist_px < 60.0:
                            # 贴脸近战：先转车头对准敌人，对准后直接开火，
                            # 不再要求「不碰墙的干净直线球」，避免近距离僵持
                            desired = math.atan2(target.y - tank.y,
                                                 target.x - tank.x)
                            diff = (desired - tank.heading + math.pi) % (2 * math.pi) - math.pi
                            if abs(diff) > 0.08:
                                self.world.rotate_toward(tid, desired, dt, turn_rate=10.0)
                            if abs(diff) < 0.35 or dist_px < 34.0:
                                self.world.fire_along(tid, tank.heading, cooldown=cooldown)
                        elif self.world.shot_outcome(tid, tank.heading) == "enemy":
                            self.world.fire_along(tid, tank.heading, cooldown=cooldown)

    def _unstuck_ai(self, tid: str) -> None:
        """AI 长时间未移动时先物理脱困，再重决策；若仍无路径则强制给脱困路径。"""
        self.world.unstick_tank(tid)
        self.ai.think(tid, "astar", source="ai_unstuck")
        path = self.ai.last_path.get(tid)
        if path is not None and getattr(path, "found", False) and getattr(path, "path", None):
            return
        me = self.world.tank(tid)
        if not me:
            return
        goal = self.world.safe_tile_for(tid) or (
            self.world.map.width - 2, self.world.map.height - 2)
        gx, gy = self.world.arena.cell_center(*goal)
        self.ai.last_path[tid] = self.pathfinding.plan_points(
            self.nav_algo, self.world.fine_graph, (me.x, me.y), (gx, gy),
            source="ai_unstuck", owner=tid)

    # ---- 命令分发 ----
    def execute(self, raw: str) -> list[str]:
        parts = [p.strip() for p in raw.split(";") if p.strip()]
        if not parts:
            return []
        cmds: list[Command] = []
        lines: list[str] = []
        for p in parts:
            cmd = self.command.parse(p)
            if cmd is None:
                head = p.split()[0] if p.split() else p
                lines.append(f"unknown command: {head}（输入 help 或 comp {head[:4]} 查看 Trie 补全）")
                continue
            cmds.append(cmd)
            self.bus.publish(DomainEvent(Ev.COMMAND_PARSED, "command", {
                "command": cmd.name, "raw": cmd.raw,
            }))
        if cmds:
            for cmd in self.command.schedule(cmds):
                res = self.dispatch(cmd)
                if not res:
                    continue
                if isinstance(res, list):
                    lines.extend(res)
                else:
                    lines.append(res)
        self.cmd_output = lines
        return lines

    def dispatch(self, cmd: Command) -> str | list[str]:
        handlers = {
            "spawn": self.uc_spawn, "move": self.uc_move, "navigate": self.uc_navigate,
            "fire": self.uc_fire, "firepoint": self.uc_firepoint,
            "plan": self.uc_plan, "ai": self.uc_ai, "bag": self.uc_bag,
            "threat": self.uc_threat, "find": self.uc_find, "comp": self.uc_comp,
            "replay": self.uc_replay, "undo": self.uc_undo, "show": self.uc_show,
            "bench": self.uc_bench, "help": self.uc_help, "reset": self.uc_reset,
            "demo": self.uc_demo, "quit": self.uc_quit,
        }
        fn = handlers.get(cmd.name)
        if fn is None:
            return f"unknown command: {cmd.name}"
        return fn(cmd)

    # ---- 命令实现 ----
    def uc_spawn(self, cmd: Command) -> str:
        try:
            n = int(cmd.arg(0, "1"))
        except ValueError:
            return "usage: spawn <n> [player|enemy] [x,y]"
        team = cmd.arg(1, "enemy")
        if team not in ("player", "enemy"):
            return "usage: spawn <n> [player|enemy] [x,y]"
        fixed = self._parse_coord(cmd.arg(2)) if cmd.arg(2) else None
        out = []
        for i in range(max(1, min(n, 20))):
            pos = (fixed[0] + i, fixed[1]) if fixed else None
            tank = self.world.add_tank(team, pos, human=(team == "player"))
            self.retrieval.index([tank])
            out.append(tank.id)
        return f"spawned {team}: {', '.join(out)}"

    def uc_move(self, cmd: Command) -> str:
        tid = cmd.arg(0)
        try:
            c = (int(cmd.arg(1)), int(cmd.arg(2)))
        except ValueError:
            return "usage: move <tank_id> <x> <y>"
        tank = self.world.tank(tid)
        if not tank:
            return f"no tank {tid}"
        snap = {"tank": tid, "x": tank.x, "y": tank.y, "pos": tank.pos,
                "heading": tank.heading}
        ok = self.world.move_tank(tid, c)
        if ok:
            self._move_history.append(snap)
        return f"move {tid} -> {c}: {'ok' if ok else 'blocked'}"

    def uc_navigate(self, cmd: Command) -> str:
        """鼠标指针寻路。

        point 模式：目标 = 离鼠标指针最近的可通行点（压在墙上自动吸附最近可走点），
        不再朝远处固定 460px 投影点行驶；方向模式保留给 CLI 手动调用。
        """
        pid = cmd.arg(0)
        me = self.world.tank(pid)
        if not me:
            return f"no tank {pid}"
        try:
            x, y = float(cmd.arg(1)), float(cmd.arg(2))
        except ValueError:
            return "usage: navigate <tank_id> <x> <y> [point]"
        missile = self._controlled_missile()
        if missile is not None and me.human and missile.owner_id == pid:
            # 遥控导弹期间：鼠标导航改为控制导弹飞行方向，坦克停在原地
            self.player_path.pop(pid, None)
            if missile.bounce_lock <= 0:
                missile.heading = math.atan2(y - missile.y, x - missile.x)
            return ""
        start = (me.x, me.y)
        fg = self.world.fine_graph
        if cmd.arg(3) == "point":
            cursor = (x, y)
            self.aim_points[pid] = cursor      # 车头/炮口始终指向鼠标指针方向
            if math.hypot(cursor[0] - me.x, cursor[1] - me.y) < 12.0:
                self.player_path.pop(pid, None)
                return ""
            # 目标点不能穿墙：连坦克中心与鼠标指针，若线段穿过墙，
            # 把目标截在直线穿过第一道墙之前（坦克一侧），再吸附到该侧最近可通行点
            goal = None
            dx, dy = cursor[0] - start[0], cursor[1] - start[1]
            dist = math.hypot(dx, dy)
            hit_t = self.world.arena.first_wall_hit(
                start[0], start[1], cursor[0], cursor[1])
            if hit_t is not None and dist > 1e-6:
                margin = TANK_CLEARANCE + 1.0
                stop_d = max(0.0, hit_t * dist - margin)
                ux, uy = dx / dist, dy / dist
                anchor = (start[0] + ux * stop_d, start[1] + uy * stop_d)
                goal = fg.nearest_walkable_point(anchor, branch_from=start)
            else:
                goal = fg.nearest_walkable_point(cursor, branch_from=start)
        else:
            length = math.hypot(x, y)
            if length < 1e-6:
                return ""
            ux, uy = x / length, y / length
            self.aim_points[pid] = (start[0] + ux * 160.0, start[1] + uy * 160.0)
            goal = fg.nearest_walkable_point(fg.clamp_point(
                (start[0] + ux * 160.0, start[1] + uy * 160.0)))
        if math.hypot(goal[0] - start[0], goal[1] - start[1]) < 8.0:
            self.player_path.pop(pid, None)
            return ""
        # 记录当前鼠标导航目标（粗格），供侧栏实时三算法对比使用
        self.last_nav_goal = self.world.arena.world_to_cell(goal[0], goal[1])
        pp = self.player_path.get(pid)
        if pp is not None and getattr(pp, "found", False) and pp.path:
            end = pp.path[-1]
            # 迟滞：指针小幅抖动（<28px）不重算路径，行进更顺滑
            if math.hypot(end[0] - goal[0], end[1] - goal[1]) < 28:
                return ""
        res = self.pathfinding.plan_points(
            self.nav_algo, fg, start, goal, source="navigate", owner=pid)
        self.last_report["nav"] = res
        if res.found and not res.path:
            self.player_path.pop(pid, None)
            return ""
        if res.found and res.path:
            self.player_path[pid] = res
            return (f"NAV {pid} algo={res.algorithm} expanded={res.expanded} "
                    f"cost={res.cost:.0f} ms={res.elapsed_ms:.2f}")
        return f"navigate {pid}: no path"

    def set_aim(self, pid: str, x: float, y: float) -> None:
        """设置指针朝向目标（GUI 每次鼠标位置变化都会调用，不受寻路节流影响）。"""
        missile = self._controlled_missile()
        if missile is not None and missile.owner_id == pid:
            # 遥控导弹期间：指针直接牵引导弹飞行方向；反弹锁定期内不覆盖航向
            if missile.bounce_lock <= 0:
                missile.heading = math.atan2(y - missile.y, x - missile.x)
            return
        tank = self.world.tank(pid)
        if tank and tank.alive:
            self.aim_points[pid] = (x, y)

    def _controlled_missile(self):
        """返回正在被人类玩家遥控的导弹（若无则返回 None）。"""
        for m in self.world.missiles:
            t = self.world.tank(m.owner_id)
            if t and t.human:
                return m
        return None

    def uc_fire(self, cmd: Command) -> str:
        shooter = cmd.arg(0)
        target = cmd.arg(1)
        me = self.world.tank(shooter)
        if not me:
            return f"no tank {shooter}"
        ok, reason = self.world.can_fire(shooter)
        if not ok:
            return f"fire {shooter}: {reason}"
        if target == "nearest":
            enemies = [t for t in self.world.tanks.values()
                       if t.alive and t.team != me.team]
            if not enemies:
                return "no enemy"
            target = min(enemies, key=lambda t: (
                abs(t.pos[0] - me.pos[0]) + abs(t.pos[1] - me.pos[1]))).id
        if not self.world.tank(target):
            return f"no target {target}"
        ok = self.world.fire(shooter, target)
        return f"fire {shooter} -> {target}: {'fired' if ok else 'failed'}"

    def uc_firepoint(self, cmd: Command) -> str:
        pid = cmd.arg(0)
        try:
            point = (float(cmd.arg(1)), float(cmd.arg(2)))
        except ValueError:
            return "usage: firepoint <tank_id> <x> <y>"
        missile = self._controlled_missile()
        if missile is not None and missile.owner_id == pid:
            return ""                       # 遥控导弹期间不切回普通发弹
        if self.world.fire_toward(pid, point):
            return ""
        _, reason = self.world.can_fire(pid)
        return f"firepoint {pid}: {reason}"

    def uc_plan(self, cmd: Command) -> str:
        avoid = "--avoid" in cmd.args
        args = [a for a in cmd.args if a != "--avoid"]
        sub = args[0] if args else "astar"
        if sub == "compare":
            a = self._parse_coord(args[1]) if len(args) > 1 else None
            b = self._parse_coord(args[2]) if len(args) > 2 else None
            if not a or not b or not self.world.map.in_bounds(a) or not self.world.map.in_bounds(b):
                return "usage: plan compare <x,y> <x,y>"
            results = self.pathfinding.compare(self.world.map, a, b)
            self.last_report["compare"] = results
            return ""
        if sub not in ("bfs", "dijkstra", "astar"):
            return "usage: plan <bfs|dijkstra|astar> <x,y> <x,y> [--avoid] | plan compare <x,y> <x,y>"
        joined = " ".join(args[1:])
        if "->" in joined:
            left, right = joined.split("->", 1)
            start, goal = self._parse_coord(left), self._parse_coord(right)
        else:
            start = self._parse_coord(args[1]) if len(args) > 1 else None
            goal = self._parse_coord(args[2]) if len(args) > 2 else None
        if not start or not goal:
            return "usage: plan <algo> <x,y> <x,y> [--avoid]"
        if not self.world.map.in_bounds(start) or not self.world.map.in_bounds(goal):
            return "coordinates out of map"
        opts = None
        if avoid:
            enemies = [t.pos for t in self.world.tanks.values()
                       if t.alive and t.team != "player"]
            opts = PathOptions(avoid_enemies=True, avoid_points=enemies)
        res = self.pathfinding.plan(sub, self.world.map, start, goal, opts)
        self.last_report["path"] = res
        return ""

    def uc_ai(self, cmd: Command) -> str:
        sub = cmd.arg(0)
        if sub == "force" and cmd.arg(1) == "threat":
            level = cmd.arg(2, "HIGH").upper()
            tid = cmd.arg(3) or self._first_ai_tank()
            if not tid or not self.world.tank(tid):
                return "no tank"
            bb = self.ai.blackboards.setdefault(tid, Blackboard(self_id=tid))
            bb.forced_threat = level
            return f"threat forced to {level} for {tid}（下次 ai think 必走对应分支）"
        if sub == "clear" and cmd.arg(1) == "threat":
            tid = cmd.arg(2) or self._first_ai_tank()
            bb = self.ai.blackboards.get(tid or "")
            if bb:
                bb.forced_threat = None
            return f"threat override cleared for {tid}"
        if sub == "think":
            tid = cmd.arg(1)
        else:
            tid = cmd.arg(0) if self.world.tank(cmd.arg(0)) else cmd.arg(1)
        if not tid or not self.world.tank(tid):
            tid = self._first_ai_tank()
        if not tid:
            return "no tank"
        intent, path = self.ai.think(tid)
        trace = self.decision.trace()
        self.last_report["bt"] = trace
        self.last_report["bt_tank"] = tid
        self.last_report["bt_intent"] = intent
        self.last_agent_report[tid] = {
            "intent": intent.kind, "target": intent.target_id, "trace": trace,
            "expanded": path.expanded if path else 0,
            "cost": path.cost if path else 0.0,
            "found": bool(path and path.found),
        }
        return (f"AI {tid} intent={intent.kind} target={intent.target_id} "
                f"path_found={bool(path and path.found)} "
                f"expanded={path.expanded if path else 0}")

    def uc_bag(self, cmd: Command) -> str:
        if cmd.arg(0) != "optimize":
            return "usage: bag optimize"
        items = supply_demo_items()
        plan = self.decision.optimize_bag(items, BAG_CAPACITY)
        self.last_report["bag"] = plan
        self.last_report["bag_scope"] = "supply_demo"
        kinds = [i.kind for i in plan.chosen]
        return (f"BAG[补给清单] value={plan.value} weight={plan.chosen_weight}/{BAG_CAPACITY} "
                f"chosen={kinds}")

    def uc_threat(self, cmd: Command) -> str:
        if cmd.arg(0) != "topk":
            return "usage: threat topk <k> [heap|sort]"
        try:
            k = int(cmd.arg(1, "3"))
        except ValueError:
            return "usage: threat topk <k> [heap|sort]"
        method = cmd.arg(2, "heap")
        if method not in ("heap", "sort"):
            method = "heap"
        self.last_report["topk_method"] = method
        tanks = [t for t in self.world.tanks.values() if t.alive]
        if not tanks:
            return "no tanks"
        origin = next((t for t in tanks if t.human),
                      next((t for t in tanks if t.team == "player"), tanks[0]))
        enemies = [t for t in tanks if t.team != origin.team]
        if not enemies:
            return "no enemies"
        result = self.retrieval.rank_threats(origin, enemies, k, method)
        self.last_report["topk"] = (result, method)
        return ""

    def uc_find(self, cmd: Command) -> str:
        eid = cmd.arg(0)
        if not eid:
            return "usage: find <entity_id>"
        ent = self.retrieval.by_id(eid) or self.world.get(eid)
        entities = self.retrieval.all_entities() or list(self.world.tanks.values())
        rounds = 500
        t0 = time.perf_counter()
        for _ in range(rounds):
            self.retrieval.by_id(eid)
        hash_ms = (time.perf_counter() - t0) / rounds * 1000
        t0 = time.perf_counter()
        for _ in range(rounds):
            next((e for e in entities if getattr(e, "id", "") == eid), None)
        scan_ms = (time.perf_counter() - t0) / rounds * 1000
        self.bus.publish(DomainEvent(Ev.ENTITY_FOUND, eid, {"hit": bool(ent)}))
        if scan_ms > hash_ms:
            extra = f"vs 线性 {scan_ms:.4f}ms ({scan_ms / max(hash_ms, 1e-9):.1f}x)"
        else:
            extra = "(n 较小时线性扫描常数更小；n=10000 见 benchmark)"
        return f"FIND {eid}: {'hit' if ent else 'miss'} | 哈希 {hash_ms:.4f}ms {extra}"

    def uc_comp(self, cmd: Command) -> str:
        prefix = cmd.arg(0)
        if not prefix:
            return "usage: comp <prefix>"
        cands = self.command.complete(prefix)
        return f"Trie 补全 '{prefix}' -> {cands}" if cands else f"Trie 补全 '{prefix}' -> 无匹配"

    def uc_replay(self, cmd: Command) -> str | list[str]:
        n = 6
        raw_n = cmd.arg(1) if cmd.arg(0) == "last" else cmd.arg(0)
        if raw_n:
            try:
                n = int(raw_n)
            except ValueError:
                return "usage: replay last <n>"
        events = self.stream.replay(n)
        self.last_report["replay"] = events
        self.bus.publish(DomainEvent(Ev.REPLAY_REQUESTED, "stream", {
            "n": n, "count": len(events),
        }))
        lines = [f"REPLAY last {len(events)} events:"]
        for ev in events:
            lines.append(f"  #{ev.seq:04d} {ev.type:<18} {ev.aggregate_id:<10} "
                         f"{self._brief_payload(ev.payload)}")
        return lines

    @staticmethod
    def _brief_payload(payload: dict) -> str:
        keys = ("raw", "command", "order", "target", "by", "damage", "self_kill",
                "intent", "value", "weight", "factor", "algo")
        parts = []
        for k in keys:
            if k in payload and payload[k] not in (None, "", []):
                v = payload[k]
                if k == "intent" and hasattr(v, "kind"):
                    v = v.kind
                parts.append(f"{k}={v}")
        return " ".join(parts[:4])

    def uc_undo(self, cmd: Command | None = None) -> str:
        if self._move_history:
            snap = self._move_history.pop()
            tank = self.world.tank(snap["tank"])
            if tank:
                tank.x, tank.y = snap["x"], snap["y"]
                tank.heading = snap["heading"]
                tank.pos = snap["pos"]
                return f"UNDO move {snap['tank']} -> {snap['pos']}"
        ev = self.stream.undo()
        return f"UNDO event {ev.type if ev else 'empty'}"

    def uc_show(self, cmd: Command) -> str | list[str]:
        what = cmd.arg(0, "map")
        if what == "map":
            return "MAP_RENDER"
        if what == "window":
            try:
                secs = float(cmd.arg(1, "3"))
            except ValueError:
                secs = 3.0
            total = self.stream.damage_in_last(secs)
            parts = [f"WINDOW last {secs:g}s total_damage={total:.0f}"]
            for tank in self.world.tanks.values():
                d = self.stream.damage_in_last(secs, tank.id)
                if d > 0:
                    parts.append(f"{tank.id}={d:.0f}")
            return " | ".join(parts)
        if what == "bb":
            tid = cmd.arg(1) or self._first_ai_tank()
            bb = self.ai.blackboards.get(tid)
            if not bb:
                if tid and self.world.tank(tid):
                    bb = Blackboard(self_id=tid)
                    self.ai.perception.sync(bb)
                else:
                    return "no blackboard"
            return (f"BB {tid}: ammo={bb.self_ammo} enemy={bb.nearest_enemy_id}"
                    f"({bb.nearest_enemy_dist}) dmg3s={bb.damage_3s:.0f} "
                    f"threat={bb.threat_level} danger={bb.bullet_danger} "
                    f"safe={bb.safe_tile}")
        return "usage: show map | show window [s] | show bb <tank_id>"

    def uc_bench(self, cmd: Command) -> str:
        return "BENCH_ALL"

    def uc_help(self, cmd: Command | None = None) -> str:
        return help_text()

    def uc_quit(self, cmd: Command | None = None) -> str:
        return "bye"

    def uc_reset(self, cmd: Command | None = None) -> str:
        self.start_match()
        label = "双人模式" if self.mode == "versus" else "单人模式"
        return (f"match reset: {label} · 无限对局 · 胜场/回合清零 · 新地图 #{self.world.seed}"
                f"（每局最后存活者计 1 胜场并换图，直到主动退出）")

    def uc_demo(self, cmd: Command) -> list[str]:
        """一键路演演示：依次触发各算法模块并输出可观察结果。"""
        lines: list[str] = []
        if not self.world.tanks:
            self.start_match()
        end = f"{COLS - 2},{ROWS - 2}"
        self.uc_plan(Command("plan", ["compare", "1,1", end], 3))       # M4
        enemy = self._first_ai_tank()
        if enemy:
            lines.append(self.uc_ai(Command("ai", ["think", enemy], 3)))  # M3 BT
        self.uc_threat(Command("threat", ["topk", "3", "heap"], 3))     # M2
        lines.append(self.uc_bag(Command("bag", ["optimize"], 3)))      # M3 DP
        replay = self.uc_replay(Command("replay", ["last", "6"], 1))    # M1
        if isinstance(replay, list):
            lines.extend(replay)
        elif replay:
            lines.append(replay)
        lines.insert(0, "DEMO: 三算法对比(P) → 行为树(I) → Top-K(T) → 背包DP(B) → 回放(R)")
        return lines

    # ---- 工具 ----
    def _first_ai_tank(self) -> str:
        for tank in self.world.tanks.values():
            if not tank.human and tank.alive:
                return tank.id
        for tank in self.world.tanks.values():
            if not tank.human:
                return tank.id
        tanks = list(self.world.tanks.values())
        return tanks[0].id if tanks else ""

    @staticmethod
    def _parse_coord(s: str):
        if not s:
            return None
        s = s.strip().replace("，", ",")
        if "," in s:
            a, b = s.split(",", 1)
        else:
            parts = s.split()
            if len(parts) < 2:
                return None
            a, b = parts[0], parts[1]
        try:
            return (int(a.strip()), int(b.strip()))
        except ValueError:
            return None

    def _on_round_started(self, e: DomainEvent) -> None:
        """每局结束后的下一回合：新地图生效，清掉旧地图上的寻路/对比面板数据。"""
        for key in ("compare", "path", "nav"):
            self.last_report.pop(key, None)
        self.last_nav_goal = None
        self.player_path.clear()
        self.ai.last_path.clear()
        self.ai.last_intent.clear()
        self.last_agent_report.clear()
        self._think_acc.clear()
        self.ai_missile_paths.clear()
        self._ai_missile_nav_acc.clear()
        self._ai_stall.clear()
        self._ai_last_pos.clear()
        for tank in self.world.tanks.values():
            self.stream.clear_entity(tank.id)
            if not tank.human:
                tank.fire_cd = 0.6        # 新图开局给玩家一点反应时间
                # 换图后立即触发一次 AI 决策，避免新图开局静止一个决策间隔
                self._think_acc[tank.id] = self.ai_interval

    def _on_tank_died(self, e: DomainEvent) -> None:
        """坦克阵亡时清理其 AI 决策与导弹导航状态，避免残留状态影响其他智能体。"""
        tid = e.aggregate_id
        self.ai.blackboards.pop(tid, None)
        self.ai.last_path.pop(tid, None)
        self.ai.last_intent.pop(tid, None)
        self._think_acc.pop(tid, None)
        self._ai_stall.pop(tid, None)
        self._ai_last_pos.pop(tid, None)
        self.player_path.pop(tid, None)
        self.aim_points.pop(tid, None)
        self.last_agent_report.pop(tid, None)
        # World.apply_hit 已移除阵亡者的导弹，这里同步清理失效的导航路径
        live = {m.id for m in self.world.missiles}
        for mid in list(self.ai_missile_paths):
            if mid not in live:
                self.ai_missile_paths.pop(mid, None)
                self._ai_missile_nav_acc.pop(mid, None)

    def _on_tank_spawned(self, e: DomainEvent) -> None:
        if not e.payload.get("respawn"):
            return
        tid = e.payload.get("tank") or e.aggregate_id
        self.ai.last_path.pop(tid, None)
        self.ai.last_intent.pop(tid, None)
        self._think_acc[tid] = self.ai_interval
        self.player_path.pop(tid, None)
        self.stream.clear_entity(tid)
        self.last_agent_report.pop(tid, None)
