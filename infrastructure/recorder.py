"""事件记录器：供端到端测试与回放使用。"""
from __future__ import annotations

from domain.events import DomainEvent, EventBusPort


class EventRecorder:
    def __init__(self, bus: EventBusPort):
        self.events: list[DomainEvent] = []
        bus.subscribe("*", self.record)
        # 订阅所有已知类型（简单总线不支持通配则回退为读取 log）
        self._bus = bus

    def record(self, event: DomainEvent) -> None:
        self.events.append(event)

    def types(self) -> list[str]:
        if self.events:
            return [e.type for e in self.events]
        return self._bus.event_log() and [e.type for e in self._bus.event_log()] or []
