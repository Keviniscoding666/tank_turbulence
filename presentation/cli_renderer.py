"""CLI 渲染器：订阅 EventBus 事件，把算法效果打印到终端（路径 / 对比 / BT / DP / Top-K / 事件流）。"""
from __future__ import annotations

from domain.events import DomainEvent, EventBusPort, Ev
from .cli_view import render_path


class CLIRenderer:
    def __init__(self, bus: EventBusPort, app):
        self.bus = bus
        self.app = app
        self.quiet = False
        for et in (Ev.PATH_COMPUTED, Ev.ALGO_COMPARED, Ev.BT_TRACE,
                   Ev.BAG_OPTIMIZED, Ev.THREAT_RANKED, Ev.DAMAGE_APPLIED,
                   Ev.TANK_DIED, Ev.WINDOW_UPDATED, Ev.TANK_FIRED,
                   Ev.COMMAND_SCHEDULED, Ev.PATH_INVALIDATED,
                   Ev.TANK_SPAWNED, Ev.ROUND_STARTED,
                   Ev.PICKUP_TAKEN, Ev.BEAM_FIRED, Ev.SHIELD_BLOCKED,
                   Ev.MISSILE_LAUNCHED, Ev.MISSILE_EXPIRED):
            bus.subscribe(et, self.on_event)

    def on_event(self, e: DomainEvent) -> None:
        if self.quiet:
            return
        p = e.payload
        if e.type == Ev.COMMAND_SCHEDULED:
            order = p.get("order", [])
            if len(order) > 1:
                print(f"[CMD][SCHEDULE] {order} priorities={p.get('priorities')}")
        elif e.type == Ev.PATH_INVALIDATED:
            print(f"[PATH][INVALIDATED] map_version={p.get('version')} → 需重规划")
        elif e.type == Ev.PATH_COMPUTED:
            if p.get("source") == "ai_tick":
                return
            print("[PATH] " + render_path(p.get("result")))
        elif e.type == Ev.ALGO_COMPARED:
            print("[PATH][COMPARE]")
            print(f"  {'algo':<10}{'expanded':>10}{'cost':>8}{'ms':>10}")
            for r in p.get("results", []):
                print(f"  {r.algorithm:<10}{r.expanded:>10}{r.cost:>8.0f}"
                      f"{r.elapsed_ms:>10.3f}")
        elif e.type == Ev.BT_TRACE:
            if p.get("source") == "ai_tick":
                return
            print(f"[BT][TRACE] {e.aggregate_id}")
            for line in p.get("trace", []):
                print("  " + line)
            intent = p.get("intent")
            print(f"  → intent={getattr(intent, 'kind', intent)}")
        elif e.type == Ev.BAG_OPTIMIZED:
            print(f"[DP] capacity={p.get('capacity')} value={p.get('value')} "
                  f"weight={p.get('chosen_weight')} chosen={p.get('chosen_kinds')}")
            dp_last = p.get("dp_last") or []
            if dp_last:
                print("  dp[n][0..W] = " + " ".join(f"{v:>3}" for v in dp_last))
        elif e.type == Ev.THREAT_RANKED:
            print(f"[TOPK] method={p.get('method')} ms={p.get('ms', 0):.3f}")
            for i, ent in enumerate(p.get("entries", []), 1):
                print(f"  {i}. {ent['id']} score={ent['score']:.2f} "
                      f"ammo={ent.get('ammo')} pos={ent['pos']} dist={ent['dist']}")
        elif e.type == Ev.DAMAGE_APPLIED:
            print(f"[EVENT] #{e.seq} damage.applied target={e.aggregate_id} "
                  f"lethal={p.get('lethal')} by={p.get('by')}")
        elif e.type == Ev.WINDOW_UPDATED:
            print(f"[WINDOW] {e.aggregate_id} last3s damage={p.get('damage'):.0f} "
                  f"total={p.get('total'):.0f}")
        elif e.type == Ev.TANK_FIRED:
            print(f"[EVENT] #{e.seq} tank.fired {e.aggregate_id} target={p.get('target')} "
                  f"ammo={p.get('ammo')}")
        elif e.type == Ev.TANK_DIED:
            tag = " 自弹自伤!" if p.get("self_kill") else ""
            print(f"[EVENT] #{e.seq} tank.died {e.aggregate_id} by={p.get('by')}{tag} "
                  f"scores={p.get('scores')}")
        elif e.type == Ev.ROUND_STARTED:
            print(f"[ROUND] 第 {p.get('round')} 回合 · 新地图 #{p.get('seed')} "
                  f"· 比分 {p.get('scores')}")
        elif e.type == Ev.TANK_SPAWNED:
            if p.get("respawn"):
                print(f"[RESPAWN] {p.get('tank')} team={p.get('team')} pos={p.get('pos')}")
        elif e.type == Ev.PICKUP_TAKEN:
            name = {"pierce_beam": "穿墙光束", "remote_missile": "遥控导弹",
                    "shield": "护盾"}.get(p.get("kind"), p.get("kind"))
            print(f"[PICKUP] {e.aggregate_id} 拾取 {name}（{p.get('kind')}）")
        elif e.type == Ev.SHIELD_BLOCKED:
            print(f"[SHIELD] {e.aggregate_id} 护盾抵消一次致命伤害")
        elif e.type == Ev.BEAM_FIRED:
            print(f"[BEAM] {e.aggregate_id} 发射穿墙光束 {p.get('start')} -> {p.get('end')}")
        elif e.type == Ev.MISSILE_LAUNCHED:
            print(f"[MISSILE] {e.aggregate_id} 发射遥控导弹 {p.get('missile')} "
                  f"ttl={p.get('ttl')}s（鼠标改为控制导弹，坦克停在原地）")
        elif e.type == Ev.MISSILE_EXPIRED:
            print(f"[MISSILE] {p.get('missile')} 30s 未命中，自动消失，恢复坦克操作")
