"""AI 黑板：感知层写入，行为树与寻路读取。"""
from __future__ import annotations

from dataclasses import dataclass

from .model import Coord


@dataclass
class Blackboard:
    self_id: str = ""
    self_pos: Coord = (0, 0)
    self_ammo: int = 5
    nearest_enemy_id: str | None = None
    nearest_enemy_dist: int = 999
    threat_level: str = "LOW"       # LOW / MED / HIGH（M1 滑动窗口 / 强制覆盖）
    forced_threat: str | None = None  # ai force threat 强制等级（感知时保留）
    damage_3s: float = 0.0
    safe_tile: Coord | None = None
    current_intent: str | None = None
    map_version: int = 0
    bullet_danger: bool = False     # 弹道预测：敌方/自弹反弹后即将命中自己
    carry: str | None = None        # 当前携带主动道具（持有则不再去捡）
    shield: bool = False            # 是否已有护盾（已有时不再去捡护盾）
    nearest_pickup: Coord | None = None  # 最近的可拾取道具格
    pickup_dist: int = 999          # 到最近道具的曼哈顿格距
