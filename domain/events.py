"""领域事件契约与事件类型常量。

只定义契约（Protocol）和事件值对象，EventBus 的具体实现在 infrastructure 层。
Domain 不 import 任何上层模块。事件 payload 只携带 ID / 值对象，不携带实体引用。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Protocol


@dataclass(frozen=True)
class DomainEvent:
    """领域事件：类型、聚合 ID、值对象 payload、时间戳与全局序号。"""

    type: str
    aggregate_id: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    occurred_at: float = 0.0
    seq: int = 0


class EventBusPort(Protocol):
    def publish(self, event: DomainEvent) -> None: ...
    def subscribe(self, event_type: str,
                  handler: Callable[[DomainEvent], None]) -> None: ...
    def event_log(self) -> list[DomainEvent]: ...


class ClockPort(Protocol):
    def now(self) -> float: ...


class Ev:
    # 输入 / 命令（M5）
    COMMAND_PARSED = "command.parsed"
    COMMAND_SCHEDULED = "command.scheduled"
    COMMAND_RESULT = "command.result"
    # 感知（M2）
    ENTITY_FOUND = "entity.found"
    THREAT_RANKED = "threat.ranked"
    # 决策（M3）
    BT_TRACE = "bt.trace"
    INTENT_DECIDED = "intent.decided"
    BAG_OPTIMIZED = "bag.optimized"
    # 寻路（M4）
    PATH_COMPUTED = "path.computed"
    PATH_INVALIDATED = "path.invalidated"
    ALGO_COMPARED = "algo.compared"
    # 执行
    TANK_SPAWNED = "tank.spawned"
    TANK_MOVED = "tank.moved"
    TANK_FIRED = "tank.fired"
    BULLET_BOUNCED = "bullet.bounced"
    DAMAGE_APPLIED = "damage.applied"
    TANK_DIED = "tank.died"
    # 道具（穿墙光束 / 遥控导弹）
    PICKUP_SPAWNED = "pickup.spawned"
    PICKUP_TAKEN = "pickup.taken"
    SHIELD_BLOCKED = "shield.blocked"
    BEAM_FIRED = "beam.fired"
    MISSILE_LAUNCHED = "missile.launched"
    MISSILE_EXPIRED = "missile.expired"
    # 对局
    ROUND_STARTED = "round.started"
    DIFFICULTY_CHANGED = "difficulty.changed"
    # 事件流（M1）
    EVENT_RECORDED = "event.recorded"
    WINDOW_UPDATED = "window.updated"
    REPLAY_REQUESTED = "replay.requested"
    # 系统
    TOAST = "toast"
