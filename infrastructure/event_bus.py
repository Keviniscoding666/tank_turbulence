"""EventBus 的内存实现，实现 domain.events.EventBusPort。"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from typing import Callable

from domain.events import DomainEvent


class InMemoryEventBus:
    """同步发布/订阅事件总线：统一分配序号，支持按类型与通配符 "*" 订阅。"""

    def __init__(self):
        self._subs: dict[str, list[Callable[[DomainEvent], None]]] = defaultdict(list)
        self._log: list[DomainEvent] = []

    def publish(self, event: DomainEvent) -> None:
        # 统一由总线分配全局递增序号，保证日志 / 展示层看到一致的 #NNN
        if event.seq == 0:
            event = replace(event, seq=len(self._log) + 1)
        self._log.append(event)
        for handler in list(self._subs.get(event.type, [])):
            handler(event)
        for handler in list(self._subs.get("*", [])):
            handler(event)

    def subscribe(self, event_type: str,
                  handler: Callable[[DomainEvent], None]) -> None:
        if handler not in self._subs[event_type]:
            self._subs[event_type].append(handler)

    def event_log(self) -> list[DomainEvent]:
        return list(self._log)

    def types(self) -> list[str]:
        return [e.type for e in self._log]
