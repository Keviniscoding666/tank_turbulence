"""M3 决策：行为树（Selector/Sequence/Condition/Action + 黑板）+ 0-1 背包 DP。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal, Protocol

from ..blackboard import Blackboard
from ..events import DomainEvent, EventBusPort, Ev
from ..model import Intent, Item

BTStatus = Literal["SUCCESS", "FAILURE", "RUNNING"]


class BTNode(Protocol):
    label: str

    def tick(self, bb: Blackboard, trace: list[str]) -> BTStatus: ...


class Selector:
    """选择节点：依次尝试子节点，命中第一个 SUCCESS/RUNNING 即返回。"""

    def __init__(self, label: str, *children: BTNode):
        self.label = label
        self.children = children

    def tick(self, bb, trace):
        trace.append(f"Selector({self.label})")
        for child in self.children:
            if child.tick(bb, trace) in ("SUCCESS", "RUNNING"):
                return "SUCCESS"
        return "FAILURE"


class Sequence:
    """顺序节点：全部子节点 SUCCESS 才成功，否则短路失败。"""

    def __init__(self, label: str, *children: BTNode):
        self.label = label
        self.children = children

    def tick(self, bb, trace):
        trace.append(f"  Sequence({self.label})")
        for child in self.children:
            if child.tick(bb, trace) != "SUCCESS":
                return "FAILURE"
        return "SUCCESS"


class Condition:
    def __init__(self, label: str, fn: Callable[[Blackboard], bool]):
        self.label = label
        self.fn = fn

    def tick(self, bb, trace):
        ok = bool(self.fn(bb))
        trace.append(f"    Condition({self.label}) {'√' if ok else '×'}")
        return "SUCCESS" if ok else "FAILURE"


class Action:
    def __init__(self, label: str, kind: str):
        self.label = label
        self.kind = kind

    def tick(self, bb, trace):
        bb.current_intent = self.kind
        trace.append(f"    Action({self.label}) → intent={self.kind}")
        return "SUCCESS"


@dataclass
class BagPlan:
    chosen: list[Item]
    value: int
    dp: list[list[int]]
    chosen_weight: int = 0


def build_tank_tree() -> BTNode:
    """坦克根行为树：危险撤退 > 捡附近道具 > 攻击 > 追击 > 巡逻。

    一击必杀模式下没有「残血」概念：撤退由 M1 滑动窗口威胁等级（ai force threat）
    或弹道预测（来袭炮弹）触发；安全、未携带道具且无贴脸敌人时先去捡附近道具，
    敌人已在 2 格内则直接攻击，不再争抢道具。
    """
    return Selector(
        "root",
        Sequence("危险撤退",
                 Condition("threat=HIGH / 炮弹来袭",
                           lambda b: b.threat_level == "HIGH" or b.bullet_danger),
                 Action("set RETREAT", "retreat")),
        Sequence("拾取道具",
                 Condition("附近≤5格有可拾取道具 and 无贴脸敌人",
                           lambda b: (b.nearest_pickup is not None
                                      and b.pickup_dist <= 5
                                      and b.nearest_enemy_dist > 2)),
                 Action("set PICKUP", "pickup")),
        Sequence("攻击",
                 Condition("dist<=5 and ammo>0",
                           lambda b: b.nearest_enemy_dist <= 5 and b.self_ammo > 0),
                 Action("set ATTACK", "attack")),
        Sequence("追击",
                 Condition("has enemy", lambda b: b.nearest_enemy_id is not None),
                 Action("set CHASE", "chase")),
        Action("set PATROL", "patrol"),
    )


def knapsack(items: list[Item], capacity: int) -> BagPlan:
    """0-1 背包：dp[i][w] = max(dp[i-1][w], dp[i-1][w-wi]+vi)，并回溯选出最优组合。"""
    n = len(items)
    dp = [[0] * (capacity + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        w, v = items[i - 1].weight, items[i - 1].value
        for c in range(capacity + 1):
            best = dp[i - 1][c]
            if c >= w:
                best = max(best, dp[i - 1][c - w] + v)
            dp[i][c] = best
    chosen: list[Item] = []
    c = capacity
    for i in range(n, 0, -1):
        if dp[i][c] != dp[i - 1][c]:
            chosen.append(items[i - 1])
            c -= items[i - 1].weight
    chosen.reverse()
    return BagPlan(chosen=chosen, value=dp[n][capacity], dp=dp,
                   chosen_weight=sum(i.weight for i in chosen))


def supply_demo_items() -> list[Item]:
    """`bag optimize` / 侧栏 DP 演示用补给清单（0-1 背包：重量 ≤ 6 时价值最大）。"""
    return [
        Item("sup1", "口粮", 2, 20),
        Item("sup2", "弹药箱", 1, 12),
        Item("sup3", "燃料", 3, 26),
        Item("sup4", "零件", 2, 16),
        Item("sup5", "医疗包", 1, 14),
    ]


class DecisionService:
    def __init__(self, bus: EventBusPort | None = None):
        self.bus = bus
        self.tree = build_tank_tree()
        self._trace: list[str] = []

    def think(self, bb: Blackboard, source: str = "command") -> Intent:
        self._trace = []
        bb.current_intent = None
        self.tree.tick(bb, self._trace)
        kind = bb.current_intent or "patrol"
        target = None
        if kind in ("attack", "chase"):
            target = bb.nearest_enemy_id
        intent = Intent(kind=kind, target_id=target)  # type: ignore[arg-type]
        if self.bus:
            self.bus.publish(DomainEvent(Ev.BT_TRACE, bb.self_id,
                                         {"trace": list(self._trace),
                                          "intent": intent, "source": source}))
            self.bus.publish(DomainEvent(Ev.INTENT_DECIDED, bb.self_id,
                                         {"intent": intent, "source": source}))
        return intent

    def trace(self) -> list[str]:
        return list(self._trace)

    def optimize_bag(self, items: list[Item], capacity: int = 6) -> BagPlan:
        plan = knapsack(items, capacity)
        if self.bus:
            # payload 只带值对象 / ID，不直接塞实体引用
            self.bus.publish(DomainEvent(Ev.BAG_OPTIMIZED, "bag", {
                "capacity": capacity,
                "value": plan.value,
                "chosen_ids": [i.id for i in plan.chosen],
                "chosen_kinds": [i.kind for i in plan.chosen],
                "chosen_weight": plan.chosen_weight,
                "dp_last": list(plan.dp[-1]) if plan.dp else [],
            }))
        return plan
