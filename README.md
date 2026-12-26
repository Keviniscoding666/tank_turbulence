# 坦克动荡 Tank Turbulence

《算法设计及应用》期末大项目 · 单人独立完成 · **1 玩家 vs 2 AI 淘汰制对决 + 五模块算法全覆盖（M1–M5）**

参考开源项目 **TankTrouble** 的核心手感（白底黑线随机迷宫、连续坐标坦克、子弹碰墙镜面反弹、一击必杀），
把课程五个算法模块真正嵌进实时对局：**鼠标指向即车头/炮口朝向、A\* 寻路到指针（目标不穿墙：被墙挡住时停在第一道墙前）、AI 行为树 + 安全开火/躲弹/捡道具策略、三算法针对鼠标目标点实时对比、Top-K、背包 DP、Trie 命令、事件流与滑动窗口**，并加入穿墙光束、遥控导弹、护盾三类地图道具。

> 核心规则：**子弹一击必杀、命中即淘汰出本局**；**自己反弹回来的子弹也会打死自己**；**场上只剩最后 1 辆存活坦克才结束本局并换图**，最后存活者记 1 胜场；**AI 不会无脑开火**——开火前做弹道模拟与「无在途炮弹」检查（贴脸近战直接对准开火），来袭炮弹触发行为树撤退与 A* 重规划。

---

## 1. 快速开始

```bash
cd tank_turbulence
pip install -r requirements.txt     # 仅图形界面需要 pygame；CLI / 测试 / benchmark 零第三方依赖
python main.py                      # 图形界面（开始页选择单人 / 双人模式）
python main.py --demo               # 图形界面 + 单人模式自动演示（录制 2 分钟备份视频用）
python main.py --cli                # 终端版（零第三方依赖，现场兜底）
```

```bash
python -m unittest discover -s tests -v        # 31 条测试（7 E2E + 22 单元 + 2 架构，约 3~6 秒）
python benchmarks/run_benchmarks.py            # 真实性能对比：结果写入 benchmarks/results/
```

> 地图与对局：**无限对局，不设分数上限**——每局淘汰至只剩最后 1 辆存活坦克后，1 秒过渡换一张新随机地图，胜场持续累计，直到玩家主动退出（暂停后 Q 或关闭窗口）；`reset` 可手动清零胜场并换图。HUD 右上角显示 `回合 #N · 地图 #seed`；测试与 benchmark 固定 seed 保证可复现。

---

## 2. 玩法与操作

### 2.1 对局规则

| 规则 | 说明 |
|---|---|
| 游戏模式（开始页选择） | **单人模式**（当前玩法）：P1 鼠标 vs **2 个 AI（AI 之间也互相攻击，独立队伍 `enemy` / `enemy2`）**；**双人模式**：无 AI，P1 鼠标操作（与单人相同）+ P2 用 **A/D 原地逆时针/顺时针旋转、W 沿车头前进、S 后退、J 发射子弹**，同屏对战；暂停时 `Backspace` 可返回开始页切换模式 |
| 随机丰富地图 | **每局结束换一张新地图**：淘汰到只剩最后 1 辆存活坦克后，1 秒“换图”过渡生成新 13×9 地图（保证全图连通），全员在新图重开并刷新 9 个道具、胜场累计；生成器混用 DFS 长走廊 / Prim 多分叉 + braid 环路 / 2×2~2×3 小房间 / 3×2 中央广场（HUD 显示 `回合 #N · 地图 #seed`） |
| 无限对局（胜场累计） | **不设每局次数/分数上限**：每局最后存活者计 1 胜场并进入下一回合（换新地图、比分保留、全员满状态重开），按胜场一直累计，直到玩家主动退出（暂停后 Q / 关闭窗口）；`reset` 可手动清零胜场与回合 |
| 一击必杀与淘汰制 | 任何炮弹/光束/导弹命中坦克立即淘汰出本局，没有血条；被淘汰坦克可持有护盾抵消一次致命伤害；只剩最后 1 辆存活坦克时结束本局，1 秒换图过渡后全员重新出生 |
| 车头/炮口同向 | 炮口始终与车身 `heading` 同向（**不独立 360° 旋转**），并且**始终一起转向鼠标指针所指的方向**；A* 路径只负责绕墙移动（内部 `move_heading`），左键沿车头/指针方向开火；CLI `fire <id> <target>` 先让车头转向目标再开火 |
| 炮口碰撞体积 | 炮管是从坦克中心沿车头伸出的胶囊体（长 21px、半宽 3.5px，含圆头炮口）；`Arena.tank_fits()` 同时检测车身圆与炮管胶囊，鼠标转向、A*/WASD 移动、AI 转向全部受约束，炮口不能穿墙；炮弹从炮口中心出膛 |
| 反弹子弹 | 子弹碰墙镜面反射，每次反弹消耗 1 点寿命（初始 10 次反弹后消失） |
| 自弹风险 | 刚出膛的子弹不伤发射者；**反弹回来的己方炮弹会打死自己且不计分**（`self_kill`） |
| 弹药 | 每辆坦克最多 5 发在场炮弹，炮弹命中或寿命耗尽后返还 1 发；有开火冷却 |
| AI 安全开火 | ① 自己无在途炮弹 ② 车头正对目标且进入范围 ③ 弹道模拟为「不碰墙直接命中敌人」才开火；贴脸 <60px 时转车头对准直接开火，持有光束/导弹时优先使用道具（AI 光束 50% 打偏） |
| AI 躲弹与策略 | 弹道预测 0.9 秒内会命中自己的炮弹（含己方反弹弹）→ 行为树 `危险撤退` → A* 逃向避开弹道的安全格；行为树优先级 **危险撤退 > 捡附近可拾取道具（≤5 格且无贴脸敌人）> 攻击 > 追击 > 巡逻**；AI 导弹由 A* 导航至敌人，速度 85px/s 与坦克一致，30s 未命中自动消失 |
| 地图道具（每局 9 个） | 每局随机地图生成 9 个道具（穿墙光束、遥控导弹、护盾各 3 个），坦克边缘碰到图标即拾取（主动道具每人最多携带 1 个）：**穿墙光束**（红色菱形，一次性，左键沿车头方向发射，穿墙击杀路径上第一辆敌对坦克，持有时红色虚线提示弹道，AI 发射有 50% 打偏概率）；**遥控导弹**（橙色圆形，左键发射后坦克停在原地，鼠标改为控制导弹飞行方向，碰坦克一击必杀，30s 未命中自动消失并恢复坦克普通发弹）；**护盾**（绿色盾形，拾取后持续生效，抵消一次致命伤害后消失，不计分、不结束本局） | `domain/world.py` `spawn_pickups` / `check_pickups` / `apply_hit` / `fire_pierce_beam` / `launch_missile` / `step_missiles` |
| 动态难度 | `目标强度 = clamp(1 + 0.13×玩家领先分差, 1.00, 1.40)` 或 `clamp(1 + 0.09×AI 领先分差, 0.75, 1.00)`，平滑逼近后微调两名 AI 的决策间隔 / 移动速度 / 转向速率 / 开火冷却（HUD 实时显示 `AI 强度 ×1.00`） |

### 2.2 图形界面操作

| 输入 | 作用 |
|---|---|
| 开始页 | 点击卡片或按 `1` 单人模式 / `2` 双人模式；`←/→` 切换、`Enter` 确认；`Esc` / `Q` 退出 |
| P2（仅双人模式） | `A` 原地逆时针旋转、`D` 原地顺时针旋转（3.2 rad/s，受炮口碰撞约束）；`W` 沿车头方向前进、`S` 沿车头反方向后退（车头/炮口不翻转）；`J` 沿车头方向发射子弹 |
| 鼠标移动（地图内/窗口外） | **车头与炮口一起转向指针方向**；寻路目标不穿墙：连接坦克中心与鼠标指针，线段未碰墙时目标为指针最近可通行点，**若线段穿过墙则把目标设在直线穿过第一道墙之前（坦克一侧）**并吸附该侧最近可走点，坦克驶到墙前停下而不会绕到墙后；距车 12px 内停车；**鼠标移出游戏窗口仍持续生效**（Win32 全局光标轮询，窗口外坐标按场地边界截断后同理处理） |
| 左键（点击 / 按住，含窗口外） | 车头/炮口对准指针方向并沿该方向开火；**窗口外点击同样生效**（Win32 `GetAsyncKeyState` 全局轮询）；持有穿墙光束/遥控导弹时优先发射道具 |
| `1` / `2` / `3` | 切换鼠标寻路算法 BFS / Dijkstra / A*（侧栏实时显示扩展节点/代价/耗时） |
| `P` | 针对当前鼠标导航目标点触发三算法对比 + 地图搜索扩散动画（侧栏表格本身已实时显示） |
| `I` | 触发 AI 行为树决策，侧栏/控制台显示完整轨迹与意图 |
| `B` | 手动运行 0-1 背包 DP（侧栏容量条形图已实时显示，按 `B` 追加控制台输出） |
| `T` | 威胁 Top-K 切换最小堆 / 快排（侧栏排名已实时显示） |
| `R` | 回放最近事件 |
| `F3` | 切换 AI 路径 / 目标线调试图层 |
| `F5` | 自动演示开关（仅单人模式；自动走位、开火并轮播各算法面板，适合录制备份视频） |
| `F1` | 帮助浮层（操作 + 模块速查） |
| `空格` / `Esc` | 暂停（暂停时 `Q` 退出、`Enter` 重置胜场换图、`Backspace` 返回开始页） |
| `M` / `F11` | 静音切换 / 全屏切换 |
| `/` 或 `Enter` | 打开底部命令行；`Tab` Trie 前缀补全；`↑↓` 历史命令 |
| 侧栏按钮 | 算法切换、扩散对比、DP、Top-K 均可鼠标点击 |

> 窗口默认按桌面可用区 94%×92% 等比放大启动（1080p 约 1448×993），支持拖动缩放与 `F11` 全屏，**并保持窗口置顶**（Win32 `SetWindowPos(HWND_TOPMOST)`）；坦克与遥控导弹速度 85 px/s、炮弹速度 175 px/s，整体节奏更从容。

### 2.3 命令行速查（CLI 与图形命令台共用）

| 命令 | 用途 | 优先级 |
|---|---|---:|
| `spawn <n> [player\|enemy] [x,y]` | 生成坦克 | 5 |
| `move <id> <x> <y>` | 瞬移坦克（直线不穿墙） | 4 |
| `fire <id> <target\|nearest>` | 车头转向目标后沿车头开火（一击必杀，冷却限制） | 4 |
| `plan <bfs\|dijkstra\|astar> <x,y> <x,y> [--avoid]` | 格子寻路 + 扩展节点数 | 3 |
| `plan compare <x,y> <x,y>` | BFS / Dijkstra / A* 实测对比 | 3 |
| `ai think <id>` / `ai force threat HIGH <id>` / `ai clear threat <id>` | 行为树轨迹 / 强制威胁等级 | 3 |
| `bag optimize` | 0-1 背包 DP 最优补给组合（容量 6） | 3 |
| `threat topk <k> [heap\|sort]` | 威胁 Top-K（最小堆 / 自实现快排） | 3 |
| `find <id>` | 哈希 O(1) 查询 vs 线性扫描 | 2 |
| `comp <prefix>` | Trie 前缀补全 | 2 |
| `show map \| window [s] \| bb <id>` | ASCII 迷宫 / 3 秒伤害窗口 / AI 黑板 | 1 |
| `replay last <n>` / `undo` | 事件回放 / 撤销最近移动 | 1 |
| `reset` | 重开对局 | 6 |
| `demo` | 一键路演：三算法对比 → 行为树 → Top-K → 背包 DP → 回放 | 1 |
| `bench all` | 现场运行核心性能对比 | 1 |
| `help` / `quit` | 帮助 / 退出 | 0 |

多命令用 `;` 分隔，M5 贪心调度器按优先级重排执行（`reset` → `spawn` → `fire/…` → `ai/plan/bag/threat` → `replay` → `help`），同优先级保持输入顺序。例：

```
plan compare 1,1 11,7
ai force threat HIGH tank_2; ai think tank_2
spawn 1 player 1,1; spawn 1 enemy 11,7; fire tank_1 tank_2; replay last 6
```

---

## 3. 与考核规则逐项对应

| 规则要求 | 本项目实现 | 位置 / 证据 |
|---|---|---|
| 可运行完整系统、现场可交互、能看到算法效果 | Pygame 图形对局 + CLI 兜底；鼠标 A* 寻路、三算法针对鼠标目标点实时对比 + 扩散动画、侧栏 Top-K / 背包 DP 实时显示、AI 调试图层、自动演示、置顶与窗口外点击 | `main.py`、`presentation/pygame_view.py` |
| 分层架构 + EventBus 解耦、无环依赖 | `domain / application / infrastructure / presentation` 四层单向依赖；`main.py` 唯一组合根；跨层事件走 `EventBusPort`；AST 架构测试强制校验 | `tests/unit/test_architecture.py` |
| 5 模块集成（4–5 模块高分段） | M4 寻路 + M3 行为树与 0-1 背包 DP + M2 检索推荐 + M5 Trie/调度 + M1 事件流全部落地 | `domain/algorithms/m1~m5_*.py` |
| 至少 1 个完整业务闭环 | ① 命令/鼠标→开火/道具→反弹→一击必杀淘汰→最后存活者计胜→换图→事件流/窗口；② AI 感知→BT（含捡附近道具）→A*→安全开火/躲弹/用道具；③ M2 Top-K + M3 背包 DP 实时优化闭环 | `application/use_cases.py`、`tests/e2e/test_scenarios.py` |
| 至少 3 条端到端集成测试 | **7 条 E2E**（一击必杀闭环、反弹自伤、威胁撤退、检索+DP、寻路/调度/Trie、AI 安全开火+难度+无限胜场累计、双人模式 P1 鼠标 + P2 A/D/W/S/J 无 AI） | `tests/e2e/test_scenarios.py` |
| 时间复杂度 / 空间复杂度分析 | 见下方第 5、6 节（所有核心算法均给出复杂度与选型理由） | 本 README |
| 至少 1 组真实性能对比数据 | 表 A–E 真实运行：BFS/Dijkstra/A*、哈希/线性、堆/快排、Trie/线性、DP/暴力；附内联 SVG 图表 | `benchmarks/results/benchmark_results.md`、`charts.html` |
| 加分项：动态难度 + 道具系统 | 按分差自适应调整 AI 强度（`DIFFICULTY_CHANGED` 事件 + HUD 显示）；穿墙光束、遥控导弹、护盾三类道具与双 AI 互攻 | `UseCases._update_difficulty`、`domain/world.py` |
| Git 规范、README、requirements、备份录屏 | 本 README + `requirements.txt` + `.gitignore`；录屏说明见第 9 节 | 本目录 |

---

## 4. 分层架构与 EventBus 解耦

```
┌─────────────────────────── main.py（组合根，唯一装配各层）───────────────────────────┐
│  presentation（表现层，只读状态 + 订阅事件）   application（用例编排）                │
│    pygame_view.py / cli_renderer.py / cli_view.py / sfx.py   use_cases.py             │
│            │  只读 World / UseCases、发命令                  │  调用领域服务、tick    │
│            ▼                                                ▼                         │
│  infrastructure（实现 Port）                    domain（零外部依赖，算法与规则核心）   │
│    event_bus.py / clock.py / recorder.py         events.py / model.py / world.py      │
│                                                  arena.py / blackboard.py             │
│                                                  algorithms/m1~m5.py / services/       │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

**依赖方向（无环，架构测试强制）**

| 层 | 允许依赖 | 说明 |
|---|---|---|
| `domain` | 仅标准库 + `domain.*` | 事件契约、数据模型、几何/物理、算法、AI 服务；不 import pygame 或上层 |
| `application` | 标准库 + `domain.*` | `UseCases`：命令分发、对局 tick、AI 调度、动态难度 |
| `infrastructure` | 标准库 + `domain.*` | 实现 `EventBusPort` / `ClockPort`（内存事件总线、系统/测试时钟） |
| `presentation` | 标准库 + `domain.*` + `pygame` + 同层 | Pygame / CLI 渲染与输入；只读状态、订阅事件播放特效 |
| `main.py` | 全部 | 组合根：唯一 new 各层并注入的地方 |

**EventBus 事件流（payload 只带 ID / 值对象）**

```
命令输入 → COMMAND_PARSED → COMMAND_SCHEDULED → 分发执行
AI: perception → BT_TRACE / INTENT_DECIDED → PATH_COMPUTED → TANK_FIRED → BULLET_BOUNCED → DAMAGE_APPLIED → TANK_DIED → TANK_SPAWNED(respawn)
M1: 订阅上述事件 → EVENT_RECORDED / WINDOW_UPDATED；M2: ENTITY_FOUND / THREAT_RANKED；M3: BAG_OPTIMIZED；M4: ALGO_COMPARED
对局: ROUND_STARTED / DIFFICULTY_CHANGED
表现层订阅 TANK_FIRED/BULLET_BOUNCED/DAMAGE_APPLIED/TANK_DIED/ALGO_COMPARED 播放粒子、震屏、音效与搜索扩散动画
```

`tests/unit/test_architecture.py` 用 AST 静态扫描所有源码的 import：校验分层白名单、domain 零框架依赖、模块级 DFS 无循环依赖，答辩可现场运行。

---

## 5. 五大算法模块：选型与复杂度

| 模块 | 数据结构 / 算法 | 时间复杂度 | 空间复杂度 | 游戏中的落地 | 可观察入口 |
|---|---|---|---|---|---|
| **M4 寻路** `m4_pathfinding.py` | 图 + 二叉堆 + BFS / Dijkstra / A*；FineGraph 预计算邻接表；路径平滑；A* 用 `(f, h)` 二级堆键优先靠近目标 | BFS O(V+E)；Dijkstra/A* O((V+E)logV) 均摊更小 | O(V) | 玩家鼠标实时精寻路、AI 追击/撤退/捡道具/巡逻、AI 导弹 A* 导航、针对鼠标目标点的三算法实时对比 | `plan` / `plan compare` / 鼠标寻路 / 侧栏实时对比 / `P` 键扩散动画 |
| **M3 决策** `m3_decision.py` | 行为树（Selector / Sequence / Condition / Action）+ 黑板；0-1 背包 DP | 行为树 O(节点数)；DP O(nW) | O(节点数)；DP O(nW)（可滚动到 O(W)） | AI 优先级决策（危险撤退 > 捡附近道具 > 攻击 > 追击 > 巡逻）；`bag optimize` 容量 6 最优补给组合实时展示 | `ai think` / `ai force threat HIGH` / `I` 键 / 侧栏实时 DP 条形图 / `B` 键 |
| **M2 检索** `m2_retrieval.py` | 哈希表；自实现三路快排（三数取中 + 小侧递归防退化）；二分查找 / lower_bound；Top-K 最小堆与排序双方案 | 哈希 O(1) 均摊；快排 O(n log n) 均摊；二分 O(log n)；堆 Top-K O(n log k) | O(n) / O(k) | 实体索引哈希查询、威胁 Top-K（实时展示 + AI 目标选择）、补给性价比推荐 | `find` / `threat topk k heap\|sort` / 侧栏实时 Top-K / `T` 键切换算法 |
| **M5 指令** `m5_command.py` | Trie 前缀树；字符串前缀补全；贪心优先级调度（最大堆出队） | Trie 插入/查询 O(L)；调度 O(m log m) | O(总字符数) / O(m) | 命令解析、别名、`;` 批量命令依赖安全重排、GUI Tab 补全 | 命令台 / `comp <prefix>` |
| **M1 事件流** `m1_stream.py` | 动态数组日志、LIFO 撤销栈、FIFO 队列、按坦克粒度的 3 秒滑动窗口 | 入流 O(1)；窗口 O(1) 摊还 | O(N) | 事件审计与回放、撤销、3 秒受伤窗口 → 威胁等级 | `replay last n` / `undo` / `show window 3` / 侧栏事件流 |

**选型理由（答辩要点）**

- **为什么 A\***：BFS 无视地形代价（泥地绕不开 / 步数最短但代价高）；Dijkstra 代价最优却盲扩展；A* 曼哈顿启发式可采纳，保持最优的同时扩展节点最少（表 A：竞技场迷宫 68 vs 114，精细图 684 vs 1377）；二级堆键 `(f,h)` 让开阔区沿最优方向直插目标。
- **为什么行为树 + 0-1 背包 DP**：行为树优先级可读、可打印完整轨迹、分支可插拔；DP 在容量 6 下 O(nW) 远优于暴力 2ⁿ（表 E 加速 6000×+），并能输出 DP 表与回溯最优组合。
- **为什么 Trie / Top-K / 哈希 / 快排 / 二分**：Trie O(L) 做命令补全（表 D 快 11.7×–61.2×）；Top-K 最小堆在 k≪n 时优于全排序（表 C 7.9×–15.4×）；哈希 O(1) 精确实体查询（表 B n=10000 快 2464.4×）；自实现三路快排 + 二分用于“全面排序 / 阈值定位”场景（排行榜、分数阈值）。
- **动态难度**：依据比分差调整 AI 参数（橡皮筋平衡），是规则中明确列出的加分挑战之一。

---

## 6. 核心业务闭环

1. **玩家操作 / 命令闭环（M5→M4→执行→M1）**
   ```
   鼠标移动或命令 navigate <id> <x> <y> point
     → 朝向：车头与炮口以 16 rad/s 平滑转向指针方向（heading=angle，指向指针）
     → Arena.first_wall_hit(坦克中心, 指针)：若射线穿过墙，目标截在第一道墙前（留车身安全距离）
     → 否则目标 = 指针；FineGraph.nearest_walkable_point(锚点, branch_from=坦克) 只吸附坦克直线可见一侧的可走点
     → UseCases.tick 用内部 move_heading 沿 A* 路径绕墙行进（free_facing，不改变车头朝向）
     → 左键 firepoint：冷却/弹药检查 → 生成子弹
     → 子弹连续飞行、碰墙镜面反弹（BULLET_BOUNCED，每次消耗 ttl）
    → 命中坦克：一击必杀并淘汰出本局（护盾可抵消一次；自弹自伤不计分）→ DAMAGE_APPLIED / TANK_DIED
    → 只剩最后 1 辆存活 → 最后存活者 +1 胜场 → M1 记录事件并更新 3 秒滑动窗口
    → 1 秒换图过渡后进入下一回合（新随机地图、刷新 9 个道具、比分保留、全员满状态）
    → 无限对局：胜场持续累计，直到玩家主动退出（reset 手动清零）
  ```
2. **AI 智能体闭环（M2→M1→M3→M4→执行）**
   ```
   Perception.sync：M2 Top-K 选威胁目标；M1 3 秒窗口 → threat_level；弹道预测 0.9s → bullet_danger；
     过滤出当前可拾取的道具（已有护盾/主动道具则排除同类）→ safe_tile
     → 行为树：危险撤退 > 捡附近可拾取道具(≤5 格且无贴脸敌人) > 攻击(dist≤5 且有弹药) > 追击 > 巡逻
     → A* 精细图寻路 + 路径平滑，纯追踪弧线行驶；物理卡墙时 unstick_tank 脱困 + 停滞看门狗重规划
     → 持有道具优先使用：穿墙光束（AI 50% 打偏）/ 遥控导弹（A* 导航至敌人，坦克停原地）
     → 开火：贴脸 <60px 对准直接开火；否则三重门（无在途炮弹 + 车头正对 + shot_outcome()=="enemy"）
     → 看到来袭炮弹/己方反弹弹：行为树切撤退，A* 重规划到避开预测弹道的安全格
   ```
3. **检索、实时面板与背包优化闭环（M2→M3→M4）**
   ```
   M2 哈希索引实体（find O(1)）；Top-K 威胁评分（heap / sort 双实现，侧栏每帧实时显示）；
   M4 针对当前鼠标导航目标点每帧跑 BFS/Dijkstra/A* 实时对比；
   M3 0-1 背包 DP 对 5 件补给清单容量 6 求最优组合 → 侧栏实时条形图 / BAG_OPTIMIZED 事件
   ```

---

## 7. 真实性能对比数据

> 全部由 `python benchmarks/run_benchmarks.py` 在本机运行生成（Python 3.12.4 / Windows 11，2026-12-18 11:31），
> 完整结果与内联 SVG 图表：`benchmarks/results/benchmark_results.md`、`benchmarks/results/charts.html`。
> 注：benchmark 使用固定 seed=2026 的新版随机地图（含环路/房间），保证实验可复现。

### 表 A：BFS vs Dijkstra vs A*（多次运行取均值）

| 地图 | 算法 | 扩展节点 | 路径代价 | 耗时(ms) |
|---|---|---:|---:|---:|
| 空旷 20×12 | BFS / Dijkstra / A* | 180 / 180 / **27** | 26 / 26 / 26 | 0.424 / 0.573 / 0.122 |
| 泥地 20×12 | BFS / Dijkstra / A* | 180 / 178 / **67** | 44 / 28 / 28 | 0.386 / 0.563 / 0.254 |
| 迷宫 20×12 | BFS / Dijkstra / A* | 160 / 160 / **27** | 36 / 26 / 26 | 0.299 / 0.410 / 0.106 |
| 竞技场 13×9（随机地图 seed=2026） | BFS / Dijkstra / A* | 114 / 114 / **68** | 22 / 22 / 22 | 0.281 / 0.389 / 0.289 |
| 精细图 52×36（实际驾驶） | BFS / Dijkstra / A* | 1377 / 1377 / **684** | 78 / 78 / 78 | 1.043 / 1.821 / 1.428 |

**结论**：泥地上 BFS 路径代价 44 > Dijkstra/A* 的 28（无视地形）；Dijkstra 代价最优但扩展多；A* 保持最优且扩展节点最少（当前随机图竞技场约少 40%，精细图约少 50%；完美迷宫地图上优势更大）。精细图上 A* 因堆操作常数比 BFS 略慢，但节点扩展更少，仍是实时导航主算法。

### 表 B：线性扫描 vs 哈希表（O(n) vs O(1)）

| n | 线性扫描(ms) | 哈希(ms) | 加速比 |
|---:|---:|---:|---:|
| 100 | 0.0019 | 0.0001 | 37.3× |
| 1000 | 0.0189 | 0.0000 | 415.9× |
| 10000 | 0.2356 | 0.0001 | **2464.4×** |

### 表 C：自实现快排 Top-K vs 最小堆 Top-K（k=3）

| n | 快排全排序(ms) | 最小堆 Top-K(ms) | 加速比 |
|---:|---:|---:|---:|
| 100 | 0.122 | 0.010 | 12.9× |
| 1000 | 1.126 | 0.143 | 7.9× |
| 10000 | 12.686 | 0.826 | 15.4× |

### 表 D：线性前缀匹配 vs Trie 前缀补全

| 词条数 | 线性(ms) | Trie(ms) | 加速比 |
|---:|---:|---:|---:|
| 1000 | 0.0513 | 0.0044 | 11.7× |
| 5000 | 0.4133 | 0.0068 | 61.2× |

### 表 E：0-1 背包 DP（O(nW)）vs 暴力枚举（O(2ⁿ)），容量 W=12

| 条目数 n | 暴力枚举(ms) | 背包 DP(ms) | 加速比 | 最优值 |
|---:|---:|---:|---:|---:|
| 5 | 0.0251 | 0.02042 | 1.2× | 78 |
| 10 | 0.9962 | 0.03694 | 27.0× | 86 |
| 15 | 47.0615 | 0.04379 | 1074.6× | 168 |
| 18 | 404.8353 | 0.05831 | **6942.5×** | 138 |

> 所有表格与图表均由脚本真实运行输出，固定随机种子与测试数据；路径/耗时受系统调度影响展示趋势为主。

---

## 8. 测试

```bash
python -m unittest discover -s tests -v
# Ran 31 tests in ~3–6s — OK
```

- **E2E（7 条）** `tests/e2e/test_scenarios.py`
  1. `test_e2e_01_one_hit_kill_closed_loop`：命令闭环 → 一击必杀 → 计分 → 1s 后换新地图进入下一回合（比分保留、窗口清除）
  2. `test_e2e_01b_own_ricochet_can_kill_self`：朝贴墙壁开火 → 反弹打死自己、不计分、`self_kill` 事件
  3. `test_e2e_02_threat_retreat_and_replan`：强制威胁 / 弹道预测 → 行为树危险撤退 → A* 路径
  4. `test_e2e_03_retrieval_and_knapsack`：M2 性价比 Top-K + M3 背包 DP 与暴力枚举一致 + 事件/命令
  5. `test_e2e_04_pathfinding_schedule_trie`：三算法对比、`;` 贪心调度、Trie 补全、回放、哈希查询、指针目标被墙挡住时截在第一道墙前（不穿墙/不绕到墙后）
  6. `test_e2e_05_ai_safe_fire_difficulty_infinite_match`：25s 仿真 AI 开火命中且 **自弹自伤 = 0**、动态难度、胜场突破 5 后继续累计换图、reset
  7. `test_e2e_06_versus_mode_mouse_and_tank_controls_no_ai`：双人模式两辆人类坦克、无输入时 P2 不动（无 AI）、A/D 原地转向 + W/S 前进后退、J 沿车头开火、P1 鼠标瞄准开火、换图仍保持双人模式
- **单元（22 条）** `tests/unit/test_algorithms.py`：M1 滑动窗口/队列/撤销/回放、M2 快排/二分/Top-K/哈希、M3 行为树分支/背包 DP、M4 A* 最优且扩展更少/竞技场/FineGraph 平滑/指针最近可通行点吸附/随机地图多 seed 差异+全连通+regenerate、M5 Trie/调度、一击必杀/自伤/车头炮口同向且指向指针/free_facing 移动不转头/炮口碰撞体积（抵墙停下、贴墙转向阻挡）/drive_manual 原地转向与前进后退 + J 开火/淘汰到最后一辆才换图且比分保留/道具生成拾取与穿墙光束/遥控导弹命中与 30s 超时/护盾抵消一次致命伤害。
- **架构（2 条）** `tests/unit/test_architecture.py`：AST 分层依赖白名单 + 模块级无环检查 + domain 零框架依赖。

---

## 9. 路演 7 分钟脚本与兜底方案

| 时间 | 展示动作 | 对应评分点 |
|---|---|---|
| 0–1 min | `python main.py` 进入开始页，选择单人模式或双人模式；一句话定位：TankTrouble 手感 + 五模块算法可观察 | 可运行性 |
| 1–3 min | 鼠标带坦克 A* 寻路、左键射击；压到道具演示**穿墙光束（红色虚线弹道）、遥控导弹（坦克停原地、鼠标控导弹）、护盾（抵消一次致命伤害）**；说明一击必杀淘汰制、最后存活者胜出换图与无限胜场累计 | 核心玩法 / M4 / 道具 |
| 3–4 min | 移动鼠标看侧栏针对当前目标点的三算法实时对比（扩展/代价/耗时）；按 `P` 触发搜索扩散动画；按 `1/2/3` 切换鼠标寻路算法 | 算法深度 + 实验验证 |
| 4–5 min | 按 `I` 看 AI 行为树轨迹（含「拾取道具」分支）；`ai force threat HIGH tank_2` 演示撤退 + A* 重规划；讲解双 AI 互攻、AI 捡道具/用道具、安全开火与躲弹 | M3 / M4 / 创意 |
| 5–6 min | 侧栏直接展示实时 0-1 背包 DP 条形图与 Top-K 威胁排名；按 `T` 切换 heap/sort、按 `B` 追加 DP 输出；按 `F3` 打开 AI 路径调试图层；`/` 输入批量命令演示 Trie/贪心调度 | M3 / M2 / M5 |
| 6–7 min | 讲架构图（四层 + EventBus + AST 无环测试）、复杂度表与 benchmark 实测数据；翻到踩坑复盘 | 解耦 / 复杂度 / 规范 |
| 7–10 min | 答辩抽问（见第 11 节） | 答辩 |

**防超时兜底**：
- 现场 1 分钟跑不起来 → 立刻切 `docs/video/demo_backup.mp4`（2 分钟备份录屏）或 `python main.py --cli` / 互动命令 `demo`。
- 命令记不住 → `help` 打印全部命令；`bench all` 现场跑核心对比；`F1` 呼出帮助浮层。
- 依赖问题 → CLI、测试、benchmark 全部零第三方依赖；仅图形界面需要 pygame。
- **2 分钟备份录屏说明**：文件名 `demo_backup.mp4`，放到 `docs/video/`；路演前一天 22:00 前提交。录制建议：运行 `python main.py --demo`（F5 可随时开关自动演示），内容覆盖 1 玩家 vs 2 AI 淘汰对局 → 三类道具拾取与使用 → 三算法实时对比/扩散动画 → AI 行为树/躲弹/捡道具 → 背包 DP/Top-K 实时面板 → 回放。

---

## 10. 踩坑复盘（真实问题与修复）

| 坑 | 现象 / 根因 | 修复 |
|---|---|---|
| 1. pygame 字体枚举崩溃 | pygame 2.6.1 在 Windows 枚举注册表字体时 `initsysfonts_win32` 抛 TypeError | 直接用 `pygame.font.Font(msyh.ttc/msyhbd.ttc, size)` 加载字体并缓存，2× 超采样缩小保持锐利 |
| 2. A* 放行但坦克卡墙 | FineGraph 寻路 clearance 与行驶碰撞阈值不一致，且逐帧扫描全部墙段效率低 | 统一 `TANK_CLEARANCE`；Arena 预计算格间通路 + 格内邻墙索引，FineGraph 启动时预计算邻接表（1872 节点） |
| 3. 鼠标寻路跑到远处/指向场外失败 | 早期沿鼠标方向固定取 460px 远处的投影点，鼠标微动或停在近处时坦克仍驶向远处；投影点还会落在墙内/场外；鼠标移出窗口后 SDL 不再发 MOUSEMOTION，寻路中断 | 改为 point 模式：`FineGraph.nearest_walkable_point(指针)` 按环搜索吸附离指针最近的可通行点（压墙/场外先夹回）；Win32 `GetCursorPos + ScreenToClient` 每帧轮询全局光标，鼠标移出窗口继续把窗口外坐标夹回场地边缘生成目标；距车 12px 内停车；路径平滑减少转折点 |
| 4. 批量命令顺序反了 | 早期按 `fire > plan > spawn` 贪心调度，导致 `spawn; fire` 中 fire 先执行找不到坦克 | M5 优先级修正为 `reset(6) > spawn(5) > fire/navigate/aim/move(4) > ai/plan/bag/threat(3) > …`，保证依赖顺序 |
| 5. M1 滑动窗口恒为 0 | 冻结 dataclass 事件直接赋值报错；伤害 payload 没有 damage；窗口未按坦克区分 | `dataclasses.replace` 生成带时间戳/序号新事件；伤害事件带值；按 `entity_id` 分桶滑动窗口，复活时清理 |
| 6. AI 无脑开火 / 补刀导致自弹自伤 | ① 弹道模拟步长与实际步进不一致，多次反弹后预测偏差；② 第一发已必杀时又补发第二发，目标死后第二发在迷宫反弹回来打死 AI | ① `shot_outcome` 只承认“不碰墙直接命中”的干净直线球，步长细化 1.5px；② 安全开火三重门增加“无在途炮弹”，实测 25s/60s 仿真 AI 自伤 0；③ 感知预测 0.9s 弹道（含己方反弹弹）触发撤退躲弹 |
| 7. AI 转向绕圈 / 追不到人 | 纯追踪在目标位于侧后方时边转边开，在 1 格宽走廊绕小圈甚至顶墙 | 角度差 > 1.15 rad 时原地快速转向，转正后再前进，显著改善追击与玩家鼠标手感 |
| 8. 画面拉伸与鼠标坐标错位 | 逻辑画布按显示器尺寸 `scale` 直接拉伸，`_to_logical` 的等比缩放偏移与实际不一致 | 离屏逻辑画布 + 等比居中缩放/黑边；窗口可缩放，F11 全屏切换；鼠标用同一 `scale/offx/offy` 映射 |
| 9. 命令行/底栏对比度与布局 | 深色输入条配深色文字看不清；输出 6 行溢出 CMD 区；侧栏盖住 HUD 右侧 | 重做底部深色命令台（浅色文字 + Trie 候选）、4 行输出；侧栏从 HUD 下方开始绘制；文本渲染缓存使帧耗时降到 ~9ms |
| 10. 炮塔 / 车身朝向混乱 | 早期炮塔独立 360° 跟鼠标/目标旋转，车身按路径走，视觉与子弹方向不一致；后来车头跟路径方向，又不指向鼠标 | 车头与炮口统一：`angle=heading` 同步并以 16 rad/s 转向**鼠标指针方向**；移动用独立 `move_heading` 沿 A* 路径绕墙（`free_facing=True`），两者互不干扰；点击/开火瞬间一起对准指针方向 |
| 11. 测试与实现脱节 | 初始 4 条 E2E 中 3 条失败（开火未推进子弹、伤害值缺失、瞬移穿墙） | 重写 31 条测试：推进真实时间步进、固定确定性场景、补充自伤/安全开火/难度/无限胜场累计/双人模式 A/D+W/S+J/车头炮口同向且指向指针/炮口碰撞体积/free_facing/指针吸附/随机地图/淘汰制换图/道具与护盾/架构测试，全部通过 |
| 12. 鼠标寻路起步抖动、行进不顺 | ① 路径首点是规划时自身位置，起步会顺旧车头抽动一帧；② 跨点挑“可见近点”导致目标在身后时原地打转；③ 大转角用硬阈值启停切换；④ 邻墙索引漏登记墙段端点两侧格子，拐角可能卡进墙角 | ① 路径首点立即跳过并直接以真实位置平滑起点；② 按路径顺序跟踪首个未到路点（不再跨点倒选）；③ 速度随转向角连续衰减 + 大角度加速转向，消除启停；④ 墙段索引按端点两侧 ±1 格登记；导航迟滞 28px 减少重算；实测直线行驶 0 帧停顿、转向无符号翻转 |
| 13. 地图固定 / 有限局数 | 早期 `World` 固定 `seed=2026`，启动和重开都是同一张完美迷宫；后来虽每次击毁换图但仍有“先得 5 分结束”的上限与结算冻结 | `Arena` 支持 DFS 长走廊 / Prim 多分叉生成树 + braid 环路 / 小房间 / 中央广场变体 + 随机打通内墙；`App` 默认随机 seed；**移除上限/结算/winner 机制，改为无限对局 + 淘汰制**：命中即淘汰出本局，只剩最后 1 辆存活坦克才记 1 胜场并进入 1 秒换图过渡（`round_resetting` → `_start_new_round()`）生成新地图、全员新图重开、刷新 9 个道具、比分与统计保留，`ROUND_STARTED` 事件驱动 HUD/控制台/地图图层刷新；仅玩家暂停后 Q/关闭窗口或 `reset` 才结束/清零；测试用 `deterministic_rounds` 递增 seed，单测验证淘汰到最后一辆才换图、胜场突破 5 仍持续累计 |
| 14b. 开始页鼠标点选后进游戏自动开炮 | 开始页点击卡片后进入游戏，`pygame.mouse.get_pressed()[0]` 在按键松开前仍为 True，`_handle_hold_fire` 每帧轮询连发导致立刻自动打出一发；同一事件批次里残留的点击也可能落到地图上 | `_start_game(from_mouse=True)` 设置 `_mouse_click_locked`：松开左键（`MOUSEBUTTONUP` 或轮询到已松开）前屏蔽地图点击与按住连发，解锁后恢复正常点击/连发；键盘 Enter/1/2 进入不受影响 |
| 16. 鼠标寻路目标点穿墙 | 指针在墙另一侧或压在墙线/邻侧格时，`nearest_walkable_point` 只按欧氏距离吸附，可能选到墙另一侧的可走点，导致坦克绕远路或目标看起来“穿墙” | 新增 `Arena.first_wall_hit(坦克中心, 指针)` 精确求射线第一次撞墙参数（墙体线段 + 场地边界，采样步长 < CELL/2 不漏检）；`navigate ... point` 若射线穿墙，则把目标截在墙前 `TANK_CLEARANCE+1` 处再吸附；`FineGraph.nearest_walkable_point(..., branch_from=坦克)` 额外要求候选点与坦克连线无墙，确保目标在坦克同一侧；射线无墙时目标仍为指针最近可走点 |
| 15. 炮口穿墙 | 车身碰撞只用了圆形安全半径（基于车宽），而炮管沿车头伸出到 21px 并带 7px 宽圆头，贴墙或转向时炮口会伸进墙体 | `Arena.tank_fits(x,y,heading)` 在车身圆之外增加炮管胶囊碰撞（中心线 0..21px、半径 3.5px，距墙中心线 ≥ `WALL_W/2+BARREL_R`）；鼠标瞄准、AI 驱动、WASD 手动驾驶与滑墙回退全部走带炮口检测的移动/转向（转向被挡时二分求最大合法角度）；炮弹从炮口中心 21px 出膛，炮口视觉圆头与碰撞胶囊一致；单测验证贴墙停距 27px 不穿墙、靠墙旋转被阻挡 |
| 14. 缺少模式选择 / 双人操作 | 之前启动直接进入单人 vs AI，无法本地双人对战 | 增加游戏开始页（卡片点击 / `1` 单人 / `2` 双人 / `Esc` 退出）；`UseCases.mode` 区分 `single` / `versus`：双人模式生成两名 `human=True` 坦克且跳过全部 AI/难度逻辑；P2 通过 `World.drive_manual(turn, throttle)`（A/D 原地旋转、W/S 沿车头进退，均受炮口碰撞约束）与 `fire_along`（J 沿车头开火）操作；P1 保持原鼠标指向 + A* 寻路 + 左键开火；HUD/坦克标签/侧栏按模式切换显示（P1/P2、双人模式无 AI）；暂停 `Backspace` 可返回开始页切换模式 |
| 17. 导弹卡墙 / 穿墙与 AI 停滞 | ① 反弹后只沿单面墙法线推离，墙角处会落进相邻墙碰撞带或推到墙另一侧；② 导航每帧把航向扭回墙面，导致墙角来回弹；③ AI 顶在墙段端点时 `drive_pursuit` 找不到合法朝向，看门狗只重规划路径 | ① `Arena.shell_fits` + 连续碰撞校验，只接受「终点合法且连线不穿墙」的位移；② 反弹航向锁定 0.18s + 卡死/连续反弹检测触发 `_escape_missile_corner` 沿畅通方向脱困；③ `World.unstick_tank()` 绕 360° 找合法朝向/位置挪出，配合停滞看门狗重决策 |
| 18. 窗口外点击与 AI 目标残留 | ① SDL 在窗口外不发 `MOUSEBUTTONDOWN`，全局光标轮询还要求前台窗口；② AI2 阵亡后其导弹与决策状态残留，AI1 停在原地 | ① Win32 `GetAsyncKeyState` 全局轮询左键 + `GetCursorPos` 强制取坐标，窗口外点击照常开火，`SetWindowPos(HWND_TOPMOST)` 保持置顶；② `apply_hit()` 阵亡时清理其导弹，`_on_tank_died()` 清理黑板/路径/思考计时器，目标失效或空路径立即重规划，`safe_tile_for()` 排除自身格 |

---

## 11. 答辩高频问答

| 问题 | 回答要点 |
|---|---|
| 为什么选 A* 而不是 BFS / Dijkstra？ | 表 A 实测：泥地 BFS 代价 44 而 A*/Dijkstra 28；竞技场迷宫 A* 扩展 68 vs 114；精细图 684 vs 1377。A* 可采纳启发式 + `(f,h)` 二级堆键兼顾最优与最少扩展。 |
| 为什么行为树 + DP？ | BT 优先级清晰、轨迹可打印（侧栏/CLI），撤退/攻击/追击/巡逻可插拔；DP 在容量 6 下 O(nW) 远优于 2ⁿ（表 E n=18、W=12 时 6942.5×），能解释最优组合。 |
| 为什么 Trie / Top-K / 哈希？ | Trie O(L) 命令补全（表 D 11.7×–61.2×）；Top-K 堆 O(n log k) 在 k≪n 时优于全排序（表 C 7.9×–15.4×）；哈希 O(1) 精确实体查询（表 B 2464.4×）。各对应真实场景而非炫技。 |
| 怎么保证无环依赖？ | Domain 定义 Port 与事件，Infra 实现；payload 只带 ID/值对象；`main.py` 唯一组合根；`test_architecture.py` 用 AST 扫描 import 做白名单 + DFS 环检测。 |
| 子弹和自伤规则？ | 一击必杀；刚出膛的子弹不伤发射者，碰墙镜面反弹后可以打死发射者自己且不计分（`self_kill`）；每辆坦克最多 5 发在场炮弹，炮弹消失返还。 |
| 炮口朝向与鼠标寻路？ | 炮口始终与车头 `heading` 同向，并一起平滑转向鼠标指针方向（`angle=heading`）；A* 只用内部 `move_heading` 负责绕墙移动；目标不穿墙：坦克中心到指针的连线若穿过墙，目标取在第一道墙之前（坦克一侧）再吸附该侧最近可走点，否则取指针最近可走点；点击开火车头/炮口一起对准指针并沿该方向出膛。 |
| AI 怎么保证不无脑开火/不打死自己？ | 开火三重门：① 无己方在途炮弹（防补刀后炮弹反弹）；② 车头正对目标且进入范围；③ `shot_outcome()` 细化步长弹道模拟返回“不碰墙直接命中敌人”。贴脸 <60px 时改为直接转车头对准开火，避免近距离僵持。另外 0.9s 弹道预测发现来袭炮弹（含己方反弹弹）走行为树危险撤退 + A* 避开弹道，实测仿真 AI 自弹自伤为 0。 |
| 三个道具怎么玩、AI 会用吗？ | 每局随机生成 9 个道具（各 3 个），坦克边缘碰到即拾取：穿墙光束（一次性穿墙击杀 + 红色虚线弹道，AI 50% 打偏）、遥控导弹（发射后坦克停原地，鼠标/A* 控导弹，30s 超时，速度 85px/s）、护盾（抵消一次致命伤害后消失）。AI 行为树含「捡附近可拾取道具」分支，拿到后会优先使用，导弹由 A* 导航至敌人并带墙角脱困。 |
| AI 强度怎么算？ | 双人模式恒为 1.00；单人模式按 `玩家胜场 − (AI1+AI2 胜场)` 计算：玩家领先时 `min(1.40, 1+0.13×diff)`，AI 领先时 `max(0.75, 1+0.09×diff)`，平滑逼近后调节决策间隔、移动速度、转向速率与开火冷却，HUD 显示 `AI 强度 ×N`。 |
| 动态障碍 / 地图变化怎么办？ | 预留 `map_version` 与 `PATH_INVALIDATED` 事件契约；游戏启动与每局结束换图均为随机 seed（HUD 显示，测试与 benchmark 固定 seed 可复现），且 AI 每次决策重算路径到移动目标，天然支持动态目标。 |
| 数据可复现吗？ | 游戏每次启动/重开随机地图 seed（HUD 显示）；测试与 benchmark 固定 `seed=2026`（`new_map_each_match=False`）+ 注入 `FakeClock` 保证确定性；benchmark 多次运行取均值并自动写入 md/html。 |
| 双人模式怎么操作？ | 开始页选择“双人模式”（或按 `2`）：无 AI，两辆人类坦克；P1 鼠标指向控制车头/炮口并按 A* 绕墙移动、左键开火；P2 用 `A/D` 原地逆时针/顺时针旋转、`W` 沿车头前进、`S` 后退、`J` 沿车头方向发射子弹；规则同单人（一击必杀淘汰、自弹可自伤、最后存活者胜出换新地图、胜场无限累计）。 |

---

## 12. Git 提交规范与提交清单

提交格式：`<type>(<scope>): <subject>`，`type ∈ feat / fix / test / docs / perf / refactor / chore`；每个模块一个 feature 分支，合入前跑通测试与 benchmark。

```bash
git init
git add .gitignore README.md requirements.txt main.py domain application infrastructure presentation tests benchmarks docs
git commit -m "feat(core): one-hit ricochet duel with safe-fire AI and five algorithm modules"
git commit -m "test(e2e): add self-kill, retreat, AI safety, knapsack and architecture tests"
git commit -m "docs(readme): add roadshow script, benchmark tables and pitfalls review"
```

示例提交信息：
- `feat(m4): add FineGraph precomputed adjacency and A* (f,h) tie-breaking`
- `fix(ai): require clean direct shot and no in-flight shell before firing`
- `test(e2e): cover ricochet self-kill and threat-based retreat`
- `perf(m1): per-entity sliding window and event log cap`
- `docs(readme): map rubric, real benchmark data and defense Q&A`

**提交清单**
- [x] `README.md`、`requirements.txt`、`.gitignore`
- [x] 完整源代码（零外部资源：图形/音效全部代码生成）
- [x] `benchmarks/run_benchmarks.py` + `benchmarks/results/benchmark_results.md` + `charts.html`
- [x] 31 条测试（7 E2E + 22 单元 + 2 架构）全部通过
- [ ] `docs/video/demo_backup.mp4` 2 分钟备份录屏（自己录制，路演前一天 22:00 前提交；`.gitignore` 忽略 `docs/video/*.mp4`，提交时需 `git add -f`）
