"""CLI 打印工具：ASCII 迷宫地图、路径热力条。"""
from __future__ import annotations

from domain.arena import COLS, ROWS


def render_map(world) -> str:
    """用 +---+ / |   | 画出带线段墙的 ASCII 迷宫（P 玩家 / E 敌人）。"""
    arena = world.arena
    occ: dict[tuple[int, int], str] = {}
    for t in world.tanks.values():
        if not t.alive:
            continue
        occ[t.pos] = "P" if (t.human or t.team == "player") else "E"
    for p in getattr(world, "pickups", {}).values():
        if not p.taken and p.pos not in occ:
            occ[p.pos] = {"pierce_beam": "B", "remote_missile": "M",
                          "shield": "S"}.get(p.kind, "?")
    lines = ["+" + "---+" * COLS]
    for y in range(ROWS):
        row = "|"
        for x in range(COLS):
            ch = occ.get((x, y), " ")
            right_open = x < COLS - 1 and arena.passable((x, y), (x + 1, y))
            row += f" {ch} " + (" " if right_open else "|")
        lines.append(row)
        if y < ROWS - 1:
            sep = "+"
            for x in range(COLS):
                down_open = arena.passable((x, y), (x, y + 1))
                sep += ("   +" if down_open else "---+")
            lines.append(sep)
        else:
            lines.append("+" + "---+" * COLS)
    lines.append(f"地图 #{world.seed} · 第 {world.round_no} 回合（随机生成） | "
                 f"图例: P 玩家  E 敌方  B 穿墙光束  M 遥控导弹  S 护盾")
    lines.append("一击必杀淘汰 · 子弹反弹可自伤 · 最后存活者胜出并换新地图 | 输入 help 查看全部命令")
    return "\n".join(lines)


def render_path(result, w: int = 60) -> str:
    """把扩展顺序画成 ASCII 热力条（* = 最终路径上的扩展点）。"""
    if result is None:
        return "(no path)"
    head = (f"algo={result.algorithm} found={result.found} "
            f"expanded={result.expanded} cost={result.cost:.0f} "
            f"steps={len(result.path)} ms={result.elapsed_ms:.3f}")
    if not result.found or not result.visited_order:
        return head
    on_path = set(result.path)
    marks = ["*" if c in on_path else "." for c in result.visited_order[:w]]
    return head + "\n  visited: " + "".join(marks)
