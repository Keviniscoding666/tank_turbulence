"""M5 指令解析与调度：Trie 前缀树 + 字符串匹配 / 前缀补全 + 贪心优先级调度。"""
from __future__ import annotations

import heapq

from ..events import DomainEvent, EventBusPort, Ev
from ..model import Command

# 命令 → 优先级（越大越先执行）。
# reset 先重置对局（6），spawn 生成实体（5）必须先于动作（4），
# 动作类按 fire/navigate/aim/firepoint(4) > ai/plan/bag/threat(3) > find/comp(2)
# > demo/replay/undo/show/bench(1) > help/quit(0) 贪心出队。
COMMAND_SPECS: dict[str, int] = {
    "reset": 6, "spawn": 5,
    "move": 4, "navigate": 4, "fire": 4, "firepoint": 4,
    "ai": 3, "plan": 3, "bag": 3, "threat": 3,
    "find": 2, "comp": 2,
    "demo": 1, "replay": 1, "undo": 1, "show": 1, "bench": 1,
    "help": 0, "quit": 0,
}
ALIASES = {"g": "spawn", "m": "move", "f": "fire", "p": "plan",
           "a": "ai", "b": "bag", "t": "threat", "h": "help", "q": "quit",
           "c": "comp", "fp": "firepoint", "nav": "navigate"}

COMMAND_DOCS: list[tuple[str, str]] = [
    ("spawn <n> [player|enemy] [x,y]", "生成坦克"),
    ("move <id> <x> <y>", "瞬移坦克（直线不穿墙）"),
    ("fire <id> <target|nearest>", "车头转向目标后沿车头开火（一击必杀，反弹可自伤）"),
    ("plan <bfs|dijkstra|astar> <x,y> <x,y> [--avoid]", "格子寻路 + 扩展节点数"),
    ("plan compare <x,y> <x,y>", "BFS / Dijkstra / A* 三算法实测对比"),
    ("ai think <id> | ai force threat HIGH <id> | ai clear threat <id>", "行为树轨迹 / 强制威胁等级"),
    ("bag optimize", "0-1 背包 DP 最优补给组合（容量 6）"),
    ("threat topk <k> [heap|sort]", "威胁 Top-K（堆 / 快排）"),
    ("find <id>", "哈希 O(1) 查询 vs 线性扫描"),
    ("comp <prefix>", "Trie 命令前缀补全"),
    ("show map | window [s] | bb <id>", "地图 / 近 N 秒伤害窗口 / AI 黑板"),
    ("replay last <n> | undo", "事件回放 / 撤销最近移动"),
    ("reset", "重置胜场与回合并换新地图（无限对局）"),
    ("demo", "一键路演演示：对比→行为树→Top-K→背包DP→回放"),
    ("bench all", "现场运行核心性能对比"),
    ("help | quit", "帮助 / 退出"),
]


class _Node:
    __slots__ = ("children", "is_end", "word")

    def __init__(self):
        self.children: dict[str, _Node] = {}
        self.is_end = False
        self.word = ""


class Trie:
    def __init__(self, words=()):
        self.root = _Node()
        for w in words:
            self.insert(w)

    def insert(self, word: str) -> None:
        n = self.root
        for ch in word:
            n = n.children.setdefault(ch, _Node())
        n.is_end = True
        n.word = word

    def contains(self, word: str) -> bool:
        n = self._walk(word)
        return bool(n and n.is_end)

    def completions(self, prefix: str, limit: int = 8) -> list[str]:
        n = self._walk(prefix)
        if not n:
            return []
        out: list[str] = []

        def dfs(node):
            if len(out) >= limit:
                return
            if node.is_end:
                out.append(node.word)
            for ch in sorted(node.children):
                dfs(node.children[ch])
                if len(out) >= limit:
                    return

        dfs(n)
        return out

    def _walk(self, text: str):
        n = self.root
        for ch in text:
            if ch not in n.children:
                return None
            n = n.children[ch]
        return n


class CommandService:
    def __init__(self, bus: EventBusPort | None = None):
        self.bus = bus
        self.trie = Trie(COMMAND_SPECS.keys())

    def parse(self, raw: str) -> Command | None:
        parts = raw.strip().lower().split()
        if not parts:
            return None
        head = ALIASES.get(parts[0], parts[0])
        if not self.trie.contains(head):
            cands = self.trie.completions(head, limit=2)
            if len(cands) == 1:
                head = cands[0]
            else:
                return None
        return Command(name=head, args=parts[1:],
                       priority=COMMAND_SPECS[head], raw=raw.strip())

    def complete(self, prefix: str) -> list[str]:
        return self.trie.completions(prefix)

    def schedule(self, commands: list[Command]) -> list[Command]:
        """贪心调度：最大堆出队（负优先级最小堆），同优先级保持输入顺序。"""
        heap = [(-c.priority, i, c) for i, c in enumerate(commands)]
        heapq.heapify(heap)
        out: list[Command] = []
        while heap:
            out.append(heapq.heappop(heap)[2])
        if self.bus:
            self.bus.publish(DomainEvent(Ev.COMMAND_SCHEDULED, "command", {
                "order": [c.name for c in out],
                "priorities": [c.priority for c in out],
            }))
        return out

    def parse_batch(self, raw: str) -> list[Command]:
        """支持 `spawn 2 enemy; fire tank_1 nearest; replay last 6` 多命令按优先级重排。"""
        cmds = [self.parse(p) for p in raw.split(";")]
        cmds = [c for c in cmds if c]
        if self.bus:
            for c in cmds:
                self.bus.publish(DomainEvent(Ev.COMMAND_PARSED, "command",
                                             {"command": c.name}))
        return self.schedule(cmds)


def help_text() -> str:
    width = max(len(cmd) for cmd, _ in COMMAND_DOCS)
    lines = ["命令速查（多命令用 ; 分隔，按优先级贪心调度；/ 打开图形命令行）："]
    for cmd, desc in COMMAND_DOCS:
        lines.append(f"  {cmd:<{width}}  {desc}")
    return "\n".join(lines)
