"""M1 事件流：动态数组 / 撤销栈 / FIFO 队列 / 滑动窗口伤害统计（支持按坦克统计）。"""
from __future__ import annotations

from collections import deque
from dataclasses import replace

from ..events import ClockPort, DomainEvent, EventBusPort, Ev


class EventStreamService:
    MAX_LOG = 2000

    def __init__(self, clock: ClockPort, bus: EventBusPort | None = None):
        self.clock = clock
        self.bus = bus
        self._log: list[DomainEvent] = []            # 动态数组：事件日志
        self._undo: list[DomainEvent] = []           # 栈 LIFO：撤销历史
        self._queue: deque[DomainEvent] = deque(maxlen=2000)  # 队列 FIFO：待消费事件
        self._window: deque[tuple[float, float]] = deque()      # 全局滑动窗口
        self._entity_windows: dict[str, deque[tuple[float, float]]] = {}
        self._seq = 0

    def append(self, event: DomainEvent) -> None:
        # DomainEvent 是不可变值对象，用 replace 生成带时间戳与序号的新实例
        self._seq += 1
        stamped = replace(event, occurred_at=self.clock.now(), seq=self._seq)
        self._log.append(stamped)
        if len(self._log) > self.MAX_LOG:
            del self._log[:len(self._log) - self.MAX_LOG]
        self._undo.append(stamped)
        if len(self._undo) > self.MAX_LOG:
            del self._undo[:len(self._undo) - self.MAX_LOG]
        self._queue.append(stamped)
        if stamped.type == Ev.DAMAGE_APPLIED:
            dmg = float(stamped.payload.get("damage", 0) or 0)
            if dmg > 0:
                self._window.append((stamped.occurred_at, dmg))
                self._entity_windows.setdefault(
                    stamped.aggregate_id, deque()).append((stamped.occurred_at, dmg))
        if self.bus:
            self.bus.publish(DomainEvent(Ev.EVENT_RECORDED, stamped.aggregate_id,
                                         {"seq": stamped.seq, "type": stamped.type}))
            if stamped.type == Ev.DAMAGE_APPLIED:
                self.bus.publish(DomainEvent(Ev.WINDOW_UPDATED, stamped.aggregate_id, {
                    "damage": self.damage_in_last(3.0, stamped.aggregate_id),
                    "total": self.damage_in_last(3.0),
                }))

    def poll(self) -> DomainEvent | None:
        return self._queue.popleft() if self._queue else None

    def undo(self) -> DomainEvent | None:
        return self._undo.pop() if self._undo else None

    def replay(self, n: int = 6) -> list[DomainEvent]:
        if n <= 0:
            return []
        return self._log[-n:]

    def log(self) -> list[DomainEvent]:
        return list(self._log)

    def pending(self) -> int:
        return len(self._queue)

    def _sum_window(self, win: deque[tuple[float, float]], seconds: float) -> float:
        now = self.clock.now()
        while win and now - win[0][0] > seconds:
            win.popleft()
        return sum(d for _, d in win)

    def damage_in_last(self, seconds: float, entity_id: str | None = None) -> float:
        """近 seconds 秒伤害：entity_id=None 为全局，否则只统计该坦克受到的伤害。"""
        if entity_id is None:
            return self._sum_window(self._window, seconds)
        win = self._entity_windows.get(entity_id)
        if not win:
            return 0.0
        return self._sum_window(win, seconds)

    def clear_entity(self, entity_id: str) -> None:
        """复活时清除该坦克的滑动窗口，避免把上一命的伤害带入新一命。"""
        self._entity_windows.pop(entity_id, None)

    def bind_to_bus(self, bus: EventBusPort) -> None:
        """订阅所有领域事件自动入流（组合根调用）。"""
        for et in (Ev.TANK_SPAWNED, Ev.TANK_MOVED, Ev.TANK_FIRED,
                   Ev.DAMAGE_APPLIED, Ev.TANK_DIED, Ev.PATH_COMPUTED,
                   Ev.BT_TRACE, Ev.INTENT_DECIDED, Ev.BAG_OPTIMIZED,
                   Ev.THREAT_RANKED, Ev.COMMAND_PARSED, Ev.DIFFICULTY_CHANGED,
                   Ev.ROUND_STARTED):
            bus.subscribe(et, self.append)
