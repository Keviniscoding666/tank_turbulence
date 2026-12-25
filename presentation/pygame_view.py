"""Pygame 图形界面：订阅 EventBus 事件 + 只读应用层 / 世界状态渲染。

表现层不修改领域状态：所有操作都通过 app.execute() / UseCases 命令接口进入应用层。
布局：顶部 HUD（88）+ 左地图 13×9 格（936×648）+ 右算法控制台（344）+ 底部命令台（142）。
"""
from __future__ import annotations

import math
import os
import random
import sys
from typing import Optional

import pygame

from domain.algorithms.m2_retrieval import threat_score
from domain.arena import (ARENA_H, ARENA_W, BARREL_LEN, BARREL_R, BARREL_W,
                          CELL, COLS, ROWS, SHELL_R,
                          TANK_H, TANK_W, WALL_W)
from domain.events import DomainEvent, Ev
from domain.model import MAX_SHELLS, Command, PathResult
from .sfx import Sfx

HUD_H = 88
SIDE_W = 344
CMD_H = 142
MAP_W, MAP_H = int(ARENA_W), int(ARENA_H)            # 936 × 648
WIN_W, WIN_H = MAP_W + SIDE_W, HUD_H + MAP_H + CMD_H  # 1280 × 878
WASD_KEYS = {pygame.K_w, pygame.K_a, pygame.K_s, pygame.K_d, pygame.K_j}

# ---- 配色：暖白纸面 + 深墨墙线 + 队伍点缀色 ----
C = {
    "bg": (246, 244, 239), "map": (255, 255, 255),
    "panel": (250, 249, 246), "panel2": (239, 236, 229),
    "line": (224, 219, 210), "card": (255, 255, 255),
    "wall": (40, 41, 47), "ink": (29, 32, 38), "dim": (111, 113, 121),
    "muted": (155, 152, 147), "white": (255, 255, 255),
    "player": (28, 78, 128), "player_dark": (16, 50, 86), "player_soft": (218, 233, 247),
    "ally": (18, 124, 116), "ally_dark": (10, 86, 80), "ally_soft": (213, 240, 236),
    "enemy": (176, 74, 68), "enemy_dark": (121, 45, 41), "enemy_soft": (250, 228, 224),
    "accent": (210, 116, 8), "accent_dark": (160, 86, 4), "accent_soft": (255, 241, 212),
    "path": (37, 99, 235), "path_soft": (155, 183, 247),
    "visited": (255, 198, 112), "frontier": (255, 150, 58),
    "good": (34, 139, 90), "bad": (190, 52, 52),
    "medkit": (40, 150, 96), "armor": (116, 96, 190), "shell": (214, 126, 44),
    "bullet_player": (24, 58, 110), "bullet_ally": (14, 104, 98),
    "bullet_enemy": (148, 50, 44),
    "console_bg": (27, 31, 41), "console_bar": (43, 49, 65),
    "console_text": (236, 238, 244), "console_dim": (148, 156, 174),
    "console_accent": (255, 190, 90),
}

INTENT_CN = {"attack": "攻击", "retreat": "撤退", "pickup": "拾取",
             "chase": "追击", "patrol": "巡逻"}
INTENT_COLOR = {"attack": "accent", "retreat": "bad", "pickup": "good",
                "chase": "player", "patrol": "muted"}

_FONT_DIR = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")


def _pick_font(names: tuple[str, ...]) -> Optional[str]:
    for n in names:
        p = os.path.join(_FONT_DIR, n)
        if os.path.isfile(p):
            return p
    return None


_FONT_REG = _pick_font(("msyh.ttc", "simhei.ttf", "simsun.ttc", "arial.ttf"))
_FONT_BOLD = _pick_font(("msyhbd.ttc", "simhei.ttf", "arialbd.ttf")) or _FONT_REG
_SS = 2
_FONT_CACHE: dict[tuple[int, bool], pygame.font.Font] = {}


def _font(size: int, bold: bool = False) -> pygame.font.Font:
    key = (size, bold)
    if key not in _FONT_CACHE:
        path = _FONT_BOLD if bold else _FONT_REG
        big = size * _SS
        if path:
            f = pygame.font.Font(path, big)
            if bold and path == _FONT_REG:
                f.set_bold(True)
        else:
            f = pygame.font.Font(None, big)
        _FONT_CACHE[key] = f
    return _FONT_CACHE[key]


def _lighten(col: tuple[int, int, int], ratio: float) -> tuple[int, int, int]:
    return tuple(int(v + (255 - v) * ratio) for v in col)  # type: ignore[return-value]


class PygameView:
    def __init__(self, app, auto_demo: bool = False):
        pygame.init()
        self.app = app
        self.sfx = Sfx()
        self._init_window()
        self.screen = pygame.Surface((WIN_W, WIN_H))
        self.world_surf = pygame.Surface((MAP_W, MAP_H))
        self.viz_surf = pygame.Surface((MAP_W, MAP_H), pygame.SRCALPHA)
        self.dim_surf = pygame.Surface((WIN_W, WIN_H), pygame.SRCALPHA)
        self.dim_surf.fill((18, 20, 26, 172))
        self._build_map_layers()
        self._map_version_seen = self.app.world.map_version

        self.clock = pygame.time.Clock()
        self.time = 0.0
        self.algorithm = app.use_cases.nav_algo
        self.cmd_active = False
        self.cmd_text = ""
        self.suggestions: list[str] = []
        self.cmd_history: list[str] = []
        self.cmd_hist_idx = 0
        self.output: list[str] = [
            "欢迎！在开始页选择单人模式（vs AI）或双人模式（P1 鼠标 / P2 A/D 转向 + W/S 进退 + J）；F1 查看帮助。",
        ]
        self.mouse_logical = (MAP_W // 2, HUD_H + MAP_H // 2)
        self._last_nav = -10.0
        self._last_shot_cmd = 0.0
        self._last_bounce_sfx = 0.0
        self.paused = False
        self.show_help = False
        self.debug_ai = False
        self._demo_flag = bool(auto_demo)
        self.auto_demo = bool(auto_demo)
        self.in_menu = (not auto_demo) and (not app.world.tanks)
        self.menu_sel = "single"
        self.wasd_pressed: set[int] = set()
        self._mouse_click_locked = False   # 开始页鼠标点击后，松开前不触发射击/点击
        self.menu_rects = {
            "single": pygame.Rect(130, 270, 490, 360),
            "versus": pygame.Rect(660, 270, 490, 360),
        }
        self._demo_t = 0.0
        self._demo_idx = 0
        self._demo_restart_t = 0.0
        self._demo_nav_t = 0.0
        self.viz: Optional[dict] = None
        self.particles: list[dict] = []
        self.floaters: list[dict] = []
        self.rings: list[dict] = []
        self.shake = 0.0
        self._text_cache: dict[tuple, pygame.Surface] = {}
        self._btn_rects: dict[str, pygame.Rect] = {}
        self._hover_btn = ""
        self._ai_cycle = 0
        self._build_buttons()
        self._subscribe()
        self._init_global_mouse()

        self.app.renderer.quiet = True   # GUI 模式关闭 CLI 终端打印
        if self.auto_demo and not self.app.world.tanks:
            self._start_game("single")
        elif self.in_menu:
            self.output.append("请选择游戏模式：单人模式（人机对战）或双人模式（P1 鼠标 / P2 A/D 转向 + W/S 进退 + J）")

    # ---- 窗口与缩放 ----
    def _init_window(self) -> None:
        info = pygame.display.Info()
        dw = info.current_w or 1280
        dh = info.current_h or 800
        # 默认窗口尽量铺满桌面可用区（不再被 1.0 上限锁死；1080p 约 1448×993）
        max_w, max_h = int(dw * 0.94), int(dh * 0.92)
        start_scale = min(1.4, max_w / WIN_W, max_h / WIN_H)
        ww = max(720, int(WIN_W * start_scale))
        wh = max(480, int(WIN_H * start_scale))
        self.windowed_size = (ww, wh)
        self.fullscreen = False
        self.display = pygame.display.set_mode(self.windowed_size, pygame.RESIZABLE)
        pygame.display.set_caption("坦克动荡 Tank Turbulence · 算法对决")
        self._recompute_viewport()

    def _recompute_viewport(self) -> None:
        dw, dh = self.display.get_size()
        self.scale = min(dw / WIN_W, dh / WIN_H)
        self.offx = (dw - WIN_W * self.scale) / 2.0
        self.offy = (dh - WIN_H * self.scale) / 2.0
        self.view_size = (max(1, int(WIN_W * self.scale)),
                          max(1, int(WIN_H * self.scale)))

    def _toggle_fullscreen(self) -> None:
        self.fullscreen = not self.fullscreen
        if self.fullscreen:
            self.display = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
        else:
            self.display = pygame.display.set_mode(self.windowed_size, pygame.RESIZABLE)
        self._recompute_viewport()
        self._set_topmost()

    def _on_resize(self, event) -> None:
        if self.fullscreen:
            self._recompute_viewport()
            return
        self.windowed_size = (max(640, event.w), max(420, event.h))
        self.display = pygame.display.set_mode(self.windowed_size, pygame.RESIZABLE)
        self._recompute_viewport()
        self._set_topmost()

    def _to_logical(self, pos) -> tuple[float, float]:
        return ((pos[0] - self.offx) / self.scale,
                (pos[1] - self.offy) / self.scale)

    def _in_map(self, lx: float, ly: float) -> bool:
        return 0 <= lx <= MAP_W and HUD_H <= ly <= HUD_H + MAP_H

    # ---- 地图静态图层 ----
    def _build_map_layers(self) -> None:
        self.map_floor = pygame.Surface((MAP_W, MAP_H))
        self.map_floor.fill(C["map"])
        # 极淡的格心点，暗示寻路网格但不抢戏
        for gy in range(ROWS):
            for gx in range(COLS):
                cx, cy = self.app.world.arena.cell_center(gx, gy)
                pygame.draw.circle(self.map_floor, (243, 242, 238), (int(cx), int(cy)), 2)
        walls = pygame.Surface((MAP_W, MAP_H), pygame.SRCALPHA)
        arena = self.app.world.arena
        for seg in arena.segments:
            pygame.draw.line(walls, (30, 32, 40, 26),
                             (seg.x1 + 2, seg.y1 + 3), (seg.x2 + 2, seg.y2 + 3),
                             int(WALL_W) + 2)
        for seg in arena.segments:
            pygame.draw.line(walls, C["wall"], (seg.x1, seg.y1), (seg.x2, seg.y2),
                             int(WALL_W))
            for px, py in ((seg.x1, seg.y1), (seg.x2, seg.y2)):
                pygame.draw.circle(walls, C["wall"], (int(px), int(py)), 2)
        pygame.draw.rect(walls, C["wall"], (0, 0, MAP_W, MAP_H), 6)
        self.map_walls = walls

    # ---- 事件订阅（只用于特效 / 可视化 / 音效，不改状态）----
    def _subscribe(self) -> None:
        bus = self.app.bus
        bus.subscribe(Ev.ALGO_COMPARED, self._on_compared)
        bus.subscribe(Ev.PATH_COMPUTED, self._on_path)
        bus.subscribe(Ev.TANK_FIRED, self._on_fired)
        bus.subscribe(Ev.BULLET_BOUNCED, self._on_bounce)
        bus.subscribe(Ev.DAMAGE_APPLIED, self._on_damage)
        bus.subscribe(Ev.TANK_DIED, self._on_died)
        bus.subscribe(Ev.TANK_SPAWNED, self._on_spawned)
        bus.subscribe(Ev.ROUND_STARTED, self._on_round_started)
        bus.subscribe(Ev.PICKUP_TAKEN, self._on_pickup_taken)
        bus.subscribe(Ev.SHIELD_BLOCKED, self._on_shield_blocked)

    # ---- 文本缓存 ----
    def _text_surf(self, text, size: int, color, bold: bool = False) -> pygame.Surface:
        key = (str(text), size, color, bold)
        surf = self._text_cache.get(key)
        if surf is None:
            big = _font(size, bold).render(str(text), True, color)
            w = max(1, big.get_width() // _SS)
            h = max(1, big.get_height() // _SS)
            surf = pygame.transform.smoothscale(big, (w, h))
            if len(self._text_cache) > 2600:
                self._text_cache.clear()
            self._text_cache[key] = surf
        return surf

    def _text_w(self, text, size: int, bold: bool = False) -> int:
        return _font(size, bold).size(str(text))[0] // _SS

    def _fit(self, text, size: int, max_w: int, bold: bool = False) -> str:
        text = str(text)
        if self._text_w(text, size, bold) <= max_w:
            return text
        while len(text) > 1 and self._text_w(text + "…", size, bold) > max_w:
            text = text[:-1]
        return text + "…"

    def _text(self, text, size, color, x, y, bold=False, center=False,
              right=False, surf=None) -> pygame.Rect:
        s = self._text_surf(text, size, color, bold)
        r = s.get_rect()
        if center:
            r.center = (int(x), int(y))
        elif right:
            r.topright = (int(x), int(y))
        else:
            r.topleft = (int(x), int(y))
        (surf or self.screen).blit(s, r)
        return r

    # ---- 按钮布局 ----
    def _build_buttons(self) -> None:
        sx, sy = MAP_W, HUD_H
        for i, algo in enumerate(("bfs", "dijkstra", "astar")):
            self._btn_rects[f"algo:{algo}"] = pygame.Rect(sx + 14 + i * 104, sy + 34, 96, 28)
        self._btn_rects["compare"] = pygame.Rect(sx + SIDE_W - 72, sy + 89, 58, 21)
        self._btn_rects["bag"] = pygame.Rect(sx + SIDE_W - 52, sy + 335, 38, 21)
        self._btn_rects["topk"] = pygame.Rect(sx + SIDE_W - 64, sy + 449, 50, 21)
        self._btn_rects["console"] = pygame.Rect(20, WIN_H - CMD_H + 104, WIN_W - 40, 30)

    def _hit_button(self, lx: float, ly: float) -> str:
        for key, rect in self._btn_rects.items():
            if rect.collidepoint(int(lx), int(ly)):
                return key
        return ""

    # ---- 全局鼠标轮询（窗口外也能继续生成寻路目标）----
    def _init_global_mouse(self) -> None:
        self._hwnd = None
        self._user32 = None
        self._ctypes = None
        self._wintypes = None
        self._last_poll_pos: Optional[tuple[int, int]] = None
        self._left_down_prev = False
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes
            info = pygame.display.get_wm_info() or {}
            hwnd = info.get("window")
            if not hwnd:
                return
            user32 = ctypes.windll.user32
            user32.GetForegroundWindow.restype = wintypes.HWND
            user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
            user32.GetCursorPos.restype = wintypes.BOOL
            user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
            user32.ScreenToClient.restype = wintypes.BOOL
            user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
            user32.GetAsyncKeyState.restype = ctypes.c_short
            user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND,
                                            ctypes.c_int, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int,
                                            wintypes.UINT]
            user32.SetWindowPos.restype = wintypes.BOOL
            self._ctypes, self._wintypes = ctypes, wintypes
            self._user32, self._hwnd = user32, hwnd
            self._last_poll_pos = self._read_global_mouse()
            self._set_topmost()
        except Exception:
            self._hwnd = None

    def _set_topmost(self) -> None:
        """Win32 SetWindowPos(HWND_TOPMOST)：窗口保持置顶；全屏/缩放后重设。"""
        if sys.platform != "win32" or self._user32 is None:
            return
        try:
            info = pygame.display.get_wm_info() or {}
            hwnd = info.get("window")
            if not hwnd:
                return
            self._hwnd = int(hwnd)
            hwnd_topmost = self._ctypes.c_void_p(-1)
            swp_nomove, swp_nosize, swp_showwindow = 0x0002, 0x0001, 0x0040
            self._user32.SetWindowPos(
                self._wintypes.HWND(self._hwnd), hwnd_topmost,
                0, 0, 0, 0, swp_nomove | swp_nosize | swp_showwindow)
        except Exception:
            pass

    def _left_button_down(self) -> bool:
        """全局左键状态：窗口外按下时 SDL 收不到 MOUSEBUTTONDOWN，用 Win32 轮询。"""
        if self._hwnd and self._user32 is not None:
            try:
                return bool(self._user32.GetAsyncKeyState(0x0001) & 0x8000)
            except Exception:
                pass
        return bool(pygame.mouse.get_pressed(num_buttons=3)[0])

    def _read_global_mouse(self, force: bool = False) -> Optional[tuple[int, int]]:
        if not self._hwnd or self._user32 is None:
            return None
        try:
            if not force:
                fg = self._user32.GetForegroundWindow()
                if not fg or int(fg) != int(self._hwnd):
                    return None
            pt = self._wintypes.POINT()
            if not self._user32.GetCursorPos(self._ctypes.byref(pt)):
                return None
            if not self._user32.ScreenToClient(self._wintypes.HWND(self._hwnd),
                                               self._ctypes.byref(pt)):
                return None
            return (int(pt.x), int(pt.y))
        except Exception:
            return None

    def _poll_global_mouse(self) -> None:
        """每帧读取系统全局光标与左键：窗口外移动/点击也继续驱动瞄准、寻路与开火。"""
        down = self._left_button_down()
        pos = self._read_global_mouse(force=down) if self._hwnd else None
        if pos is not None:
            if pos != self._last_poll_pos:
                self._last_poll_pos = pos
                self._process_mouse_position(pos)
            if down and not self._left_down_prev:
                self._handle_hold_fire()      # 窗口外按下瞬间也立刻开火一次
        self._left_down_prev = down

    # ---- 输入处理 ----
    def handle(self) -> bool:
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                return False
            if self.in_menu:
                if not self._handle_menu_event(event):
                    return False
                continue
            if event.type == pygame.VIDEORESIZE:
                self._on_resize(event)
                continue
            if event.type == pygame.MOUSEMOTION:
                self._process_mouse_position(event.pos)
            elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                if not self._mouse_click_locked:
                    self.mouse_logical = self._to_logical(event.pos)
                    self._handle_click()
            elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
                self._mouse_click_locked = False
            elif event.type == pygame.KEYDOWN:
                if not self.cmd_active and event.key in WASD_KEYS:
                    self.wasd_pressed.add(event.key)
                if not self._handle_key(event):
                    return False
            elif event.type == pygame.KEYUP:
                self.wasd_pressed.discard(event.key)
        self._poll_global_mouse()
        return True

    def _hit_menu_button(self, lx: float, ly: float) -> str:
        for key, rect in self.menu_rects.items():
            if rect.collidepoint(int(lx), int(ly)):
                return "menu:" + key
        return ""

    def _handle_menu_event(self, event) -> bool:
        if event.type == pygame.VIDEORESIZE:
            self._on_resize(event)
        elif event.type == pygame.MOUSEMOTION:
            self._process_mouse_position(event.pos)
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            lx, ly = self._to_logical(event.pos)
            self.mouse_logical = (lx, ly)
            key = self._hit_menu_button(lx, ly)
            if key:
                mode = key.split(":", 1)[1]
                # 用鼠标点卡片进入游戏：必须等这次左键松开后才允许开火/点击地图
                self._start_game(mode, from_mouse=True)
        elif event.type == pygame.KEYDOWN:
            k = event.key
            if k == pygame.K_F11:
                self._toggle_fullscreen()
            elif k in (pygame.K_1, pygame.K_KP1):
                self._start_game("single")
            elif k in (pygame.K_2, pygame.K_KP2):
                self._start_game("versus")
            elif k in (pygame.K_LEFT, pygame.K_a):
                self.menu_sel = "single"
                self.sfx.play("click", 0.2)
            elif k in (pygame.K_RIGHT, pygame.K_d):
                self.menu_sel = "versus"
                self.sfx.play("click", 0.2)
            elif k in (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_SPACE):
                self._start_game(self.menu_sel)
            elif k in (pygame.K_ESCAPE, pygame.K_q):
                return False
        return True

    def _start_game(self, mode: str, from_mouse: bool = False) -> None:
        """从开始页进入指定模式：single=单人 vs AI；versus=双人 P1 鼠标 / P2 WASD+J。"""
        self.app.use_cases.start_match(mode=mode)
        self.in_menu = False
        # 鼠标点击开始页进入游戏：屏蔽本次按键释放前的所有点击/按住开火
        self._mouse_click_locked = bool(from_mouse)
        self.paused = False
        self.show_help = False
        self.cmd_active = False
        self.cmd_text = ""
        self.suggestions = []
        self.auto_demo = bool(self._demo_flag and mode == "single")
        self.wasd_pressed.clear()
        self._last_nav = -10.0
        self._last_shot_cmd = 0.0
        self._reset_fx()
        self.sfx.play("click", 0.35)
        if mode == "versus":
            self._push_output("进入双人模式（无 AI）：P1 鼠标指向/左键开火 · P2 A/D 原地转向 + W/S 前进后退 + J 开火")
        else:
            self._push_output("进入单人模式：鼠标指向=车头/炮口+A*寻路 · 左键开火（双 AI：行为树+安全开火，AI 之间互攻）")
        if self.auto_demo:
            self._push_output("自动演示开启（F5 关闭）")

    def _return_to_menu(self) -> None:
        self.in_menu = True
        self.paused = False
        self.show_help = False
        self.auto_demo = False
        self.cmd_active = False
        self._hover_btn = ""
        self._mouse_click_locked = False
        self.wasd_pressed.clear()
        self._reset_fx()
        self._push_output("已返回开始页，请选择游戏模式")

    def _player_id(self) -> str:
        tanks = list(self.app.world.tanks.values())
        for t in tanks:
            if t.human and t.team == "player":
                return t.id
        for t in tanks:
            if t.team == "player":
                return t.id
        for t in tanks:
            if t.human:
                return t.id
        return ""

    def _p2_id(self) -> str:
        for t in self.app.world.tanks.values():
            if t.team == "enemy" and t.human:
                return t.id
        for t in self.app.world.tanks.values():
            if t.team == "enemy":
                return t.id
        return ""

    def _feed_versus_input(self) -> None:
        """把 P2 的 WASD/J 按键状态送入应用层（暂停/打字/菜单时清零）。"""
        uc = self.app.use_cases
        if uc.mode != "versus":
            return
        tid = self._p2_id()
        if not tid:
            return
        active = (not self.paused and not self.show_help and not self.cmd_active
                  and not self.auto_demo)
        if not active:
            uc.set_manual_input(tid, 0.0, 0.0, False)
            return
        keys = self.wasd_pressed
        turn = float((pygame.K_d in keys) - (pygame.K_a in keys))      # D 顺时针 / A 逆时针
        throttle = float((pygame.K_w in keys) - (pygame.K_s in keys))  # W 前进 / S 后退
        uc.set_manual_input(tid, turn, throttle, pygame.K_j in keys)

    def _first_enemy_ai(self) -> str:
        ais = [t for t in self.app.world.tanks.values() if not t.human]
        ais.sort(key=lambda t: (t.team == "player", not t.alive, t.id))
        return ais[0].id if ais else ""

    def _process_mouse_position(self, client_pos) -> None:
        """统一处理窗口内/窗口外的鼠标坐标（client_pos 为窗口客户区像素坐标）。"""
        lx, ly = self._to_logical(client_pos)
        self.mouse_logical = (lx, ly)
        if self.in_menu:
            self._hover_btn = self._hit_menu_button(lx, ly)
            if self._hover_btn:
                self.menu_sel = self._hover_btn.split(":", 1)[1]
            return
        dw, dh = self.display.get_size()
        inside = (0 <= client_pos[0] < dw) and (0 <= client_pos[1] < dh)
        if inside:
            self._hover_btn = self._hit_button(lx, ly)
            if not self.cmd_active and self._in_map(lx, ly):
                self._navigate_to_pointer(lx, ly)
        else:
            # 鼠标移出窗口：悬停清除，但指针坐标仍换算为逻辑坐标继续生成寻路目标
            self._hover_btn = ""
            if not self.cmd_active:
                self._navigate_to_pointer(lx, ly)

    def _navigate_to_pointer(self, lx: float, ly: float) -> None:
        if self.paused or self.show_help or self.auto_demo:
            return
        pid = self._player_id()
        tank = self.app.world.tank(pid)
        if not tank or not tank.alive:
            return
        wx, wy = lx, ly - HUD_H
        # 朝向不节流：每次鼠标位置变化立即更新指针方向（车头/炮口转向该方向）
        self.app.use_cases.set_aim(pid, wx, wy)
        if self.time - self._last_nav <= 0.10:
            return
        if math.hypot(wx - tank.x, wy - tank.y) < 12:
            self.app.use_cases.player_path.pop(pid, None)
            self._last_nav = self.time
            return
        self._last_nav = self.time
        # 目标 = 离指针最近的可通行点；窗口外坐标会在应用层夹回场地边缘再吸附
        self._run(f"navigate {pid} {wx:.1f} {wy:.1f} point", quiet=True)

    def _handle_click(self) -> None:
        lx, ly = self.mouse_logical
        if self.show_help:
            self.show_help = False
            return
        if self.paused:
            return
        if self.cmd_active:
            if not self._btn_rects["console"].collidepoint(int(lx), int(ly)):
                self.cmd_active = False
                self.cmd_text = ""
                self.suggestions = []
            return
        if self._btn_rects["console"].collidepoint(int(lx), int(ly)):
            self._open_cmd()
            return
        btn = self._hit_button(lx, ly)
        if btn:
            self._activate_button(btn)
            return
        if not self._in_map(lx, ly):
            return
        pid = self._player_id()
        tank = self.app.world.tank(pid)
        if tank and tank.alive and (tank.ammo > 0 or tank.carry) and tank.fire_cd <= 0:
            self._last_shot_cmd = self.time
            self._run(f"firepoint {pid} {lx:.1f} {ly - HUD_H:.1f}", quiet=True)

    def _handle_key(self, e) -> bool:
        k = e.key
        if self.cmd_active:
            self._cmd_key(e)
            return True
        if k == pygame.K_F1:
            self.show_help = not self.show_help
            self.sfx.play("click", 0.25)
            return True
        if self.show_help:
            if k in (pygame.K_ESCAPE, pygame.K_RETURN, pygame.K_SPACE):
                self.show_help = False
            elif k == pygame.K_q:
                return False
            return True
        if k == pygame.K_F11:
            self._toggle_fullscreen()
            return True
        if k == pygame.K_m:
            muted = self.sfx.toggle_mute()
            self._push_output(f"音效：{'关闭' if muted else '开启'}")
            return True
        if self.paused:
            if k == pygame.K_q:
                return False
            if k in (pygame.K_ESCAPE, pygame.K_SPACE):
                self.paused = False
            elif k == pygame.K_RETURN:
                self.paused = False
                self._reset_match_via_ui()
            elif k == pygame.K_BACKSPACE:
                self._return_to_menu()
            return True
        if k == pygame.K_ESCAPE:
            self.paused = True
            return True
        if k == pygame.K_SPACE:
            self.paused = True
            return True
        if k == pygame.K_F3:
            self.debug_ai = not self.debug_ai
            self._push_output(f"AI 路径调试图层：{'开' if self.debug_ai else '关'}")
            return True
        if k == pygame.K_F5:
            if self.app.use_cases.mode == "versus":
                self._push_output("双人模式下不可用自动演示（返回开始页可切回单人模式）")
                return True
            self.auto_demo = not self.auto_demo
            self._demo_t = 0.0
            self._push_output(f"自动演示：{'开启（适合录制备份视频）' if self.auto_demo else '关闭'}")
            return True

        w = self.app.world
        if k in (pygame.K_1, pygame.K_2, pygame.K_3):
            algo = ("bfs", "dijkstra", "astar")[k - pygame.K_1]
            self.algorithm = algo
            self.app.use_cases.nav_algo = algo
            self.sfx.play("click", 0.25)
            self._push_output(f"鼠标寻路算法切换为 {algo.upper()}")
        elif k == pygame.K_p:
            cmd = f"plan compare 1,1 {w.map.width - 2},{w.map.height - 2}"
            self._run(cmd)
        elif k == pygame.K_b:
            self._run("bag optimize")
        elif k == pygame.K_t:
            self._run("threat topk 3 heap")
        elif k == pygame.K_i:
            ais = [t for t in w.tanks.values() if not t.human and t.alive]
            if ais:
                tid = ais[self._ai_cycle % len(ais)].id
                self._ai_cycle += 1
                self._run(f"ai think {tid}")
            else:
                self._push_output("当前没有可决策的 AI 智能体")
        elif k == pygame.K_r:
            self._run("replay last 6")
        elif k in (pygame.K_SLASH, pygame.K_RETURN, pygame.K_KP_ENTER):
            self._open_cmd()
        return True

    def _open_cmd(self) -> None:
        self.cmd_active = True
        self.wasd_pressed.clear()
        self.cmd_text = ""
        self.suggestions = []
        self.cmd_hist_idx = len(self.cmd_history)

    def _update_suggestions(self) -> None:
        if not self.cmd_text or self.cmd_text.endswith(" "):
            self.suggestions = []
            return
        parts = self.cmd_text.split()
        prefix = parts[-1] if parts else ""
        cands = self.app.use_cases.command.complete(prefix) if prefix else []
        if len(parts) == 1:
            self.suggestions = [c for c in cands if c != prefix][:6]
        else:
            self.suggestions = []

    def _cmd_key(self, e) -> None:
        k = e.key
        if k == pygame.K_ESCAPE:
            self.cmd_active = False
            self.cmd_text = ""
            self.suggestions = []
            return
        if k == pygame.K_BACKSPACE:
            self.cmd_text = self.cmd_text[:-1]
        elif k == pygame.K_RETURN or k == pygame.K_KP_ENTER:
            text = self.cmd_text.strip()
            self.cmd_active = False
            self.cmd_text = ""
            self.suggestions = []
            if text:
                if not self.cmd_history or self.cmd_history[-1] != text:
                    self.cmd_history.append(text)
                self._run(text)
            return
        elif k == pygame.K_TAB:
            parts = self.cmd_text.split()
            if parts:
                cands = self.app.use_cases.command.complete(parts[-1])
                if cands:
                    parts[-1] = cands[0]
                    self.cmd_text = " ".join(parts) + " "
        elif k == pygame.K_UP:
            if self.cmd_history:
                self.cmd_hist_idx = max(0, self.cmd_hist_idx - 1)
                self.cmd_text = self.cmd_history[self.cmd_hist_idx]
        elif k == pygame.K_DOWN:
            if self.cmd_history:
                self.cmd_hist_idx = min(len(self.cmd_history), self.cmd_hist_idx + 1)
                self.cmd_text = (self.cmd_history[self.cmd_hist_idx]
                                 if self.cmd_hist_idx < len(self.cmd_history) else "")
        else:
            ch = e.unicode
            if ch and ch.isprintable() and len(self.cmd_text) < 140:
                self.cmd_text += ch
        self._update_suggestions()

    def _run(self, raw: str, quiet: bool = False) -> list[str]:
        head = raw.strip().split()[0].lower() if raw.strip() else ""
        if head == "reset":
            self._reset_fx()
        results = self.app.execute(raw) or []
        if quiet:
            return results
        self._push_output("> " + raw)
        for line in results:
            if not line or line in ("MAP_RENDER", "ALGO_COMPARED"):
                continue
            if line == "BENCH_ALL":
                line = "性能表请运行 python benchmarks/run_benchmarks.py（图表输出到 benchmarks/results/）"
            for sub in str(line).splitlines():
                self._push_output(sub)
        return results

    def _push_output(self, line: str) -> None:
        self.output.append(str(line))
        if len(self.output) > 60:
            self.output = self.output[-60:]

    def _activate_button(self, key: str) -> None:
        self.sfx.play("click", 0.25)
        if key.startswith("algo:"):
            self.algorithm = key.split(":", 1)[1]
            self.app.use_cases.nav_algo = self.algorithm
            self._push_output(f"鼠标寻路算法切换为 {self.algorithm.upper()}")
        elif key == "compare":
            w = self.app.world
            self._run(f"plan compare 1,1 {w.map.width - 2},{w.map.height - 2}")
        elif key == "bag":
            self._run("bag optimize")
        elif key == "topk":
            self._run("threat topk 3 heap")
        elif key == "console":
            self._open_cmd()

    def _reset_match_via_ui(self) -> None:
        self._reset_fx()
        self._run("reset")

    def _reset_fx(self) -> None:
        self.particles.clear()
        self.floaters.clear()
        self.rings.clear()
        self.viz = None
        self.shake = 0.0

    # ---- 事件回调：特效 / 可视化 / 音效 ----
    def _make_viz(self, r: PathResult) -> None:
        visited = list(getattr(r, "visited_order", []) or [])
        path = list(getattr(r, "path", []) or [])
        if not visited or not path:
            return
        first = visited[0]
        if not (isinstance(first, tuple) and len(first) == 2
                and isinstance(first[0], int) and isinstance(first[1], int)):
            return
        self.viz = {
            "visited": visited, "path": path, "t": 0.0,
            "dur": min(1.1, max(0.4, len(visited) * 0.006)),
            "algo": r.algorithm, "expanded": r.expanded,
            "cost": r.cost, "ms": r.elapsed_ms,
        }

    def _on_compared(self, e: DomainEvent) -> None:
        results = e.payload.get("results", [])
        chosen = next((r for r in results if r.algorithm == self.algorithm), None)
        if chosen is None and results:
            chosen = results[-1]
        if chosen is not None:
            self._make_viz(chosen)
        self.sfx.play("beep", 0.2)

    def _on_path(self, e: DomainEvent) -> None:
        if e.payload.get("source") != "command":
            return
        r = e.payload.get("result")
        if isinstance(r, PathResult):
            self._make_viz(r)

    def _burst(self, x: float, y: float, color, count: int = 10,
               speed: float = 150.0, life: float = 0.35, size: int = 3) -> None:
        for _ in range(count):
            ang = random.uniform(0, 2 * math.pi)
            sp = speed * random.uniform(0.25, 1.0)
            self.particles.append({
                "x": x, "y": y, "vx": math.cos(ang) * sp, "vy": math.sin(ang) * sp,
                "life": life * random.uniform(0.6, 1.0), "max_life": life,
                "color": color, "size": size,
            })
        if len(self.particles) > 400:
            self.particles = self.particles[-400:]

    def _floater(self, x: float, y: float, text: str, color, size: int = 16,
                 life: float = 0.85) -> None:
        self.floaters.append({"x": x, "y": y, "text": text, "color": color,
                              "t": 0.0, "life": life, "size": size})
        if len(self.floaters) > 40:
            self.floaters = self.floaters[-40:]

    def _ring(self, x: float, y: float, color, max_r: float = 42.0,
              life: float = 0.4) -> None:
        self.rings.append({"x": x, "y": y, "color": color, "r": 4.0,
                           "max_r": max_r, "t": 0.0, "life": life})

    def _on_fired(self, e: DomainEvent) -> None:
        pos = e.payload.get("pos") or (0, 0)
        self._burst(pos[0], pos[1], (255, 186, 92), count=3, speed=55,
                    life=0.12, size=2)
        self.sfx.play("fire", 0.26)

    def _on_bounce(self, e: DomainEvent) -> None:
        pos = e.payload.get("pos") or (0, 0)
        self._burst(pos[0], pos[1], (233, 180, 96), count=2, speed=45,
                    life=0.16, size=2)
        if self.time - self._last_bounce_sfx > 0.05:
            self._last_bounce_sfx = self.time
            self.sfx.play("bounce", 0.12)

    def _on_damage(self, e: DomainEvent) -> None:
        pos = e.payload.get("pos") or (0, 0)
        self._burst(pos[0], pos[1], C["bad"], count=10, speed=170,
                    life=0.28, size=3)
        self.shake = max(self.shake, 6.0)
        self.sfx.play("hit", 0.34)

    def _on_died(self, e: DomainEvent) -> None:
        p = e.payload
        pos = p.get("pos") or (0, 0)
        team = p.get("team")
        col = (C["player"] if team == "player"
               else C["ally"] if team == "enemy2" else C["enemy"])
        self._burst(pos[0], pos[1], col, count=26, speed=240, life=0.55, size=4)
        self._burst(pos[0], pos[1], (255, 180, 80), count=10, speed=150,
                    life=0.4, size=3)
        self._ring(pos[0], pos[1], col, max_r=62, life=0.5)
        if p.get("self_kill"):
            text = "自弹自伤!"
        elif p.get("team") == "enemy":
            text = "击毁 +1"
        else:
            text = "被击毁"
        self._floater(pos[0], pos[1] - 34, text, col, 19, 1.0)
        self.shake = max(self.shake, 13.0)
        self.sfx.play("death", 0.42)

    def _on_pickup_taken(self, e: DomainEvent) -> None:
        kind = e.payload.get("kind")
        if kind == "pierce_beam":
            self._push_output(f"{e.aggregate_id} 拾取【穿墙光束】：左键发射，红色虚线提示弹道，一次性穿墙击杀")
        elif kind == "remote_missile":
            self._push_output(f"{e.aggregate_id} 拾取【遥控导弹】：左键发射后坦克停在原地，鼠标控制导弹，30s 未命中自动消失")
        else:
            self._push_output(f"{e.aggregate_id} 拾取【护盾】：抵消一次致命伤害后消失")

    def _on_shield_blocked(self, e: DomainEvent) -> None:
        pos = e.payload.get("pos") or (0, 0)
        self._ring(pos[0], pos[1], C["good"], max_r=54, life=0.5)
        self._floater(pos[0], pos[1] - 34, "护盾抵消!", C["good"], 17, 1.0)
        self._push_output(f"{e.aggregate_id} 护盾抵消了一次致命伤害")

    def _on_round_started(self, e: DomainEvent) -> None:
        """每局结束后换新地图：清掉旧地图特效/搜索可视化，控制台提示新回合。"""
        self._reset_fx()
        p = e.payload
        self._push_output(f"> 第 {p.get('round')} 回合：新地图 #{p.get('seed')}"
                          f"（比分 {p.get('scores')}）")
        self.sfx.play("beep", 0.25)

    def _on_spawned(self, e: DomainEvent) -> None:
        if not e.payload.get("respawn"):
            return
        pos = e.payload.get("pos")
        if pos and isinstance(pos[0], int):
            x, y = self.app.world.arena.cell_center(*pos)
            t = e.payload.get("team")
            team_col = (C["player"] if t == "player"
                        else C["ally"] if t == "enemy2" else C["enemy"])
            self._ring(x, y, team_col, max_r=46, life=0.45)

    # ---- 每帧更新 ----
    def update(self, dt: float) -> None:
        self.time += dt
        if self.in_menu:
            return
        self._feed_versus_input()
        active = not self.paused and not self.show_help
        if active:
            if self.auto_demo:
                self._auto_demo_step(dt)
            self.app.use_cases.tick(dt)
            self._handle_hold_fire()
        self._update_fx(dt)
        if self.viz is not None:
            self.viz["t"] += dt
            if self.viz["t"] > 4.2:
                self.viz = None

    def _update_fx(self, dt: float) -> None:
        for p in self.particles:
            p["x"] += p["vx"] * dt
            p["y"] += p["vy"] * dt
            p["vx"] *= max(0.0, 1.0 - 2.2 * dt)
            p["vy"] *= max(0.0, 1.0 - 2.2 * dt)
            p["life"] -= dt
        self.particles = [p for p in self.particles if p["life"] > 0]
        for f in self.floaters:
            f["t"] += dt
        self.floaters = [f for f in self.floaters if f["t"] < f["life"]]
        for r in self.rings:
            r["t"] += dt
            r["r"] = 4 + (r["max_r"] - 4) * min(1.0, r["t"] / r["life"])
        self.rings = [r for r in self.rings if r["t"] < r["life"]]
        self.shake = max(0.0, self.shake - dt * 34.0)

    def _handle_hold_fire(self) -> None:
        if self._mouse_click_locked:
            # 开始页点选的左键还按着：等松开后再重新武装连发，避免进游戏立刻自动开炮
            if not self._left_button_down():
                self._mouse_click_locked = False
            return
        if self.auto_demo or self.cmd_active:
            return
        lx, ly = self.mouse_logical
        # 窗口外点击：沿全局光标方向开火（坐标换算后由 fire_toward 取方向）
        client_pos = self._read_global_mouse(force=True) if self._hwnd else None
        if client_pos is None:
            outside = False
        else:
            dw, dh = self.display.get_size()
            outside = not (0 <= client_pos[0] < dw and 0 <= client_pos[1] < dh)
        if not outside and not self._in_map(lx, ly):
            return
        if not self._left_button_down():
            return
        if self.time - self._last_shot_cmd < 0.05:
            return
        pid = self._player_id()
        tank = self.app.world.tank(pid)
        if tank and tank.alive and (tank.ammo > 0 or tank.carry) and tank.fire_cd <= 0:
            self._last_shot_cmd = self.time
            self._run(f"firepoint {pid} {lx:.1f} {ly - HUD_H:.1f}", quiet=True)

    def _auto_demo_step(self, dt: float) -> None:
        w = self.app.world
        self._demo_t += dt
        if self._demo_t >= 2.6:
            self._demo_t = 0.0
            enemy = self._first_enemy_ai()
            steps = [
                f"plan compare 1,1 {w.map.width - 2},{w.map.height - 2}",
                "bag optimize",
                f"ai think {enemy}" if enemy else "replay last 6",
                "threat topk 3 heap",
                f"plan astar 1,1 {w.map.width - 2},{w.map.height - 2}",
                "replay last 6",
            ]
            cmd = steps[self._demo_idx % len(steps)]
            self._demo_idx += 1
            self._run(cmd)
        # 自动玩家：车头/炮口同向，A* 追近并转向敌人；车头对准且弹道安全才开火
        pid = self._player_id()
        me = w.tank(pid)
        if not me or not me.alive:
            return
        enemies = [t for t in w.tanks.values() if t.alive and t.team != me.team]
        if not enemies:
            return
        target = min(enemies, key=lambda t: (t.x - me.x) ** 2 + (t.y - me.y) ** 2)
        self.app.use_cases.set_aim(pid, target.x, target.y)   # 车头/炮口持续面向目标
        self._demo_nav_t += dt
        if self._demo_nav_t >= 0.35:
            self._demo_nav_t = 0.0
            self.app.use_cases.uc_navigate(
                Command("navigate", [pid, f"{target.x:.1f}", f"{target.y:.1f}", "point"], 4))
        if me.ammo > 0 and me.fire_cd <= 0:
            own_bullets = any(b.owner_id == pid for b in w.bullets)
            if not own_bullets and w.shot_outcome(pid, me.heading) == "enemy":
                self.app.use_cases.uc_firepoint(
                    Command("firepoint", [pid, f"{target.x:.1f}", f"{target.y:.1f}"], 4))

    # ---- 绘制 ----
    def draw(self) -> None:
        if self.in_menu:
            self._draw_menu()
            self._present()
            return
        if self.app.world.map_version != self._map_version_seen:
            # 重开/新一局随机生成了新地图：重建静态地图图层
            self._map_version_seen = self.app.world.map_version
            self._build_map_layers()
        self.screen.fill(C["bg"])
        self._draw_world()
        ox = oy = 0
        if self.shake > 0.2:
            ox = int(random.uniform(-self.shake, self.shake))
            oy = int(random.uniform(-self.shake, self.shake) * 0.7)
        self.screen.set_clip(pygame.Rect(0, HUD_H - 2, MAP_W, MAP_H + 4))
        self.screen.blit(self.world_surf, (ox, HUD_H + oy))
        self.screen.set_clip(None)
        self._draw_hud()
        self._draw_sidebar()
        self._draw_console()
        if self.show_help:
            self._draw_help_overlay()
        elif self.paused:
            self._draw_pause_overlay()
        self._present()

    def _present(self) -> None:
        dw, dh = self.display.get_size()
        if (dw, dh) == (WIN_W, WIN_H):
            self.display.blit(self.screen, (0, 0))
        else:
            self.display.fill((22, 24, 30))
            frame = pygame.transform.smoothscale(self.screen, self.view_size)
            self.display.blit(frame, (int(self.offx), int(self.offy)))
        pygame.display.flip()

    # ---- 世界层 ----
    def _draw_world(self) -> None:
        ws = self.world_surf
        ws.blit(self.map_floor, (0, 0))
        self._draw_viz_layer(ws)
        ws.blit(self.map_walls, (0, 0))
        if self.viz is not None:
            self._draw_viz_chip(ws)
        self._draw_path_line(ws)
        if self.debug_ai:
            self._draw_debug_ai(ws)
        self._draw_pickups(ws)
        self._draw_beam_hint(ws)
        self._draw_bullets(ws)
        self._draw_missiles(ws)
        self._draw_tanks(ws)
        self._draw_fx(ws)

    def _draw_viz_layer(self, ws) -> None:
        viz = self.viz
        if not viz:
            return
        visited = viz["visited"]
        path = viz["path"]
        progress = min(1.0, viz["t"] / max(0.05, viz["dur"]))
        shown = int(progress * len(visited)) if visited else 0
        ov = self.viz_surf
        ov.fill((0, 0, 0, 0))
        for i, cell in enumerate(visited[:shown]):
            if not (0 <= cell[0] < COLS and 0 <= cell[1] < ROWS):
                continue
            x, y, s = int(cell[0] * CELL), int(cell[1] * CELL), int(CELL)
            if progress < 1.0 and i == shown - 1:
                col = (255, 150, 58, 128)
            else:
                col = (255, 196, 110, 58)
            pygame.draw.rect(ov, col, (x + 7, y + 7, s - 14, s - 14), border_radius=10)
        if progress >= 1.0 and path:
            for cell in path:
                if isinstance(cell, tuple) and len(cell) == 2 and isinstance(cell[0], int):
                    if 0 <= cell[0] < COLS and 0 <= cell[1] < ROWS:
                        x, y, s = int(cell[0] * CELL), int(cell[1] * CELL), int(CELL)
                        pygame.draw.rect(ov, (37, 99, 235, 74),
                                         (x + 9, y + 9, s - 18, s - 18), border_radius=10)
        ws.blit(ov, (0, 0))
        if progress >= 1.0 and len(path) > 1 and isinstance(path[0][0], int):
            pts = [(int(c[0] * CELL + CELL / 2), int(c[1] * CELL + CELL / 2))
                   for c in path]
            pygame.draw.lines(ws, C["path"], False, pts, 4)
            for px, py in pts:
                pygame.draw.circle(ws, C["path"], (px, py), 4)
        viz["progress"] = progress

    def _draw_viz_chip(self, ws) -> None:
        viz = self.viz
        if not viz:
            return
        label = (f"{viz['algo'].upper()} 扩展 {viz['expanded']} 节点 · "
                 f"代价 {viz['cost']:.0f} · {viz['ms']:.2f}ms")
        w = self._text_w(label, 13, True) + 20
        rect = pygame.Rect(10, 10, w, 26)
        pygame.draw.rect(ws, C["card"], rect, border_radius=8)
        pygame.draw.rect(ws, C["path"], rect, 1, border_radius=8)
        self._text(label, 13, C["path"], rect.x + 10, rect.y + 5, bold=True, surf=ws)

    def _draw_path_line(self, ws) -> None:
        pid = self._player_id()
        pp = self.app.use_cases.player_path.get(pid)
        if not pp or not getattr(pp, "found", False) or not getattr(pp, "path", None):
            return
        pts = [(float(x), float(y)) for x, y in pp.path]
        if len(pts) > 1:
            pygame.draw.lines(ws, C["path_soft"], False, pts, 5)
            pygame.draw.lines(ws, C["path"], False, pts, 2)
        ex, ey = pts[-1]
        pulse = 2 * math.sin(self.time * 6)
        pygame.draw.circle(ws, C["path"], (int(ex), int(ey)), int(8 + pulse), 2)

    def _draw_debug_ai(self, ws) -> None:
        uc = self.app.use_cases
        for tank in self.app.world.tanks.values():
            if tank.human or not tank.alive:
                continue
            col = C["enemy"]
            path = uc.ai.last_path.get(tank.id)
            if path and getattr(path, "found", False) and path.path:
                pts = [(int(x), int(y)) for x, y in path.path]
                if len(pts) > 1:
                    pygame.draw.lines(ws, _lighten(col, 0.35), False, pts, 2)
            intent = uc.ai.last_intent.get(tank.id)
            tid = tank.id
            if intent and intent.kind in ("attack", "chase") and intent.target_id:
                tgt = self.app.world.tank(intent.target_id)
                if tgt and tgt.alive:
                    pygame.draw.line(ws, _lighten(col, 0.2),
                                     (int(tank.x), int(tank.y)),
                                     (int(tgt.x), int(tgt.y)), 1)
            rep = uc.last_agent_report.get(tid, {})
            label = f"{INTENT_CN.get(rep.get('intent', ''), '…')} {rep.get('expanded', 0)}"
            self._text(label, 11, col, int(tank.x), int(tank.y) + 30,
                       bold=True, center=True, surf=ws)

    def _draw_bullets(self, ws) -> None:
        for b in self.app.world.bullets:
            px, py = int(b.pos[0]), int(b.pos[1])
            col = (C["bullet_player"] if b.owner_team == "player"
                   else C["bullet_ally"] if b.owner_team == "enemy2"
                   else C["bullet_enemy"])
            tx = int(px - b.direction[0] * 11)
            ty = int(py - b.direction[1] * 11)
            pygame.draw.line(ws, _lighten(col, 0.55), (tx, ty), (px, py), 3)
            if b.bounces > 0:                      # 已反弹：对发射者也有杀伤
                pygame.draw.circle(ws, _lighten(col, 0.35), (px, py), 7, 1)
            pygame.draw.circle(ws, col, (px, py), 4)
            pygame.draw.circle(ws, (255, 255, 255), (px, py), 1)

    def _draw_pickups(self, ws) -> None:
        """道具图标：红色菱形=穿墙光束，橙色圆+箭头=遥控导弹，绿色盾形=护盾。"""
        pulse = 0.5 + 0.5 * math.sin(self.time * 4)
        names = {"pierce_beam": "光束", "remote_missile": "导弹", "shield": "护盾"}
        for p in self.app.world.pickups.values():
            if p.taken:
                continue
            cx, cy = int(p.x), int(p.y)
            r = 13 + int(3 * pulse)
            if p.kind == "pierce_beam":
                col = C["bad"]
                pygame.draw.polygon(ws, col, [(cx, cy - r), (cx + r, cy),
                                              (cx, cy + r), (cx - r, cy)])
                pygame.draw.line(ws, C["white"], (cx - 6, cy), (cx + 6, cy), 2)
                pygame.draw.line(ws, C["white"], (cx, cy - 6), (cx, cy + 6), 2)
            elif p.kind == "shield":
                col = C["good"]
                pygame.draw.polygon(ws, col, [
                    (cx, cy - r), (cx + r - 2, cy - r + 4),
                    (cx + r - 4, cy + 4), (cx, cy + r),
                    (cx - r + 4, cy + 4), (cx - r + 2, cy - r + 4)])
                pygame.draw.line(ws, C["white"], (cx, cy - 6), (cx, cy + 5), 2)
            else:
                col = C["accent"]
                pygame.draw.circle(ws, col, (cx, cy), r)
                pygame.draw.polygon(ws, C["white"], [(cx + 7, cy),
                                                     (cx - 4, cy - 5),
                                                     (cx - 4, cy + 5)])
            pygame.draw.circle(ws, col, (cx, cy), r + 4, 1)
            self._text(names.get(p.kind, ""), 11, col, cx, cy + r + 12,
                       bold=True, center=True, surf=ws)

    def _draw_beam_hint(self, ws) -> None:
        """持有穿墙光束时用红色虚线提示弹道；发射后的光束短暂高亮显示。"""
        red = C["bad"]
        for pid, tank in self.app.world.tanks.items():
            if tank.carry == "pierce_beam" and tank.alive:
                ux, uy = math.cos(tank.heading), math.sin(tank.heading)
                x1 = tank.x + ux * BARREL_LEN
                y1 = tank.y + uy * BARREL_LEN
                t_edge = float("inf")
                for bound, v, origin in ((ARENA_W, ux, x1), (0.0, ux, x1),
                                         (ARENA_H, uy, y1), (0.0, uy, y1)):
                    if abs(v) > 1e-9:
                        t = (bound - origin) / v
                        if t > 0:
                            t_edge = min(t_edge, t)
                if math.isfinite(t_edge) and t_edge > 0:
                    total = math.hypot(ux * t_edge, uy * t_edge)
                    pos = 0.0
                    while pos < total:
                        a = min(pos + 9.0, total)
                        pygame.draw.line(ws, red,
                                         (int(x1 + ux * pos), int(y1 + uy * pos)),
                                         (int(x1 + ux * a), int(y1 + uy * a)), 2)
                        pos += 16.0
        for beam in self.app.world.beams:
            alpha = max(0, int(255 * beam.life / 0.25))
            tmp = pygame.Surface((MAP_W, MAP_H), pygame.SRCALPHA)
            pygame.draw.line(tmp, (*red, alpha),
                             (int(beam.x1), int(beam.y1)),
                             (int(beam.x2), int(beam.y2)), 9)
            pygame.draw.line(tmp, (255, 210, 210, alpha),
                             (int(beam.x1), int(beam.y1)),
                             (int(beam.x2), int(beam.y2)), 3)
            ws.blit(tmp, (0, 0))

    def _draw_missiles(self, ws) -> None:
        for m in self.app.world.missiles:
            px, py = int(m.x), int(m.y)
            ux, uy = math.cos(m.heading), math.sin(m.heading)
            pygame.draw.line(ws, C["accent"],
                             (int(px - ux * 14), int(py - uy * 14)), (px, py), 3)
            pygame.draw.circle(ws, C["accent"], (px, py), 6)
            pygame.draw.circle(ws, C["white"], (px, py), 2)
            self._text(f"{m.ttl:.0f}s", 11, C["accent_dark"], px, py - 18,
                       bold=True, center=True, surf=ws)

    def _team_colors(self, tank) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
        if tank.team == "player":
            return C["player"], C["player_dark"]
        if tank.team == "enemy2":
            return C["ally"], C["ally_dark"]
        return C["enemy"], C["enemy_dark"]

    def _draw_tanks(self, ws) -> None:
        alive = [t for t in self.app.world.tanks.values() if t.alive]
        alive.sort(key=lambda t: (t.human, t.id))       # 玩家画在最上层
        for t in alive:
            cx, cy = int(t.x), int(t.y)
            col, dark = self._team_colors(t)
            size = 68
            surf = pygame.Surface((size, size), pygame.SRCALPHA)
            o = size // 2
            body = pygame.Rect(o - int(TANK_H) // 2, o - int(TANK_W) // 2,
                               int(TANK_H), int(TANK_W))
            pygame.draw.rect(surf, dark, body, border_radius=5)
            inner = body.inflate(-3, -3)
            pygame.draw.rect(surf, col, inner, border_radius=4)
            # 履带纹理
            for ty in (body.top + 2, body.bottom - 7):
                pygame.draw.rect(surf, dark, (body.left + 3, ty, body.width - 6, 5),
                                 border_radius=2)
            rot = pygame.transform.rotate(surf, -math.degrees(t.heading))
            ws.blit(rot, rot.get_rect(center=(cx, cy)))
            # 炮口始终与车头同向（heading），不再独立 360° 旋转
            ux, uy = math.cos(t.heading), math.sin(t.heading)
            b_start = (cx + ux * 3, cy + uy * 3)
            b_end = (cx + ux * BARREL_LEN, cy + uy * BARREL_LEN)
            pygame.draw.line(ws, dark, b_start, b_end, int(BARREL_W))
            pygame.draw.circle(ws, dark, (int(b_end[0]), int(b_end[1])), int(BARREL_R))
            pygame.draw.circle(ws, dark, (cx, cy), 10)
            pygame.draw.circle(ws, col, (cx, cy), 7)
            pygame.draw.circle(ws, dark, (cx, cy), 3)
            if self.app.use_cases.mode == "versus":
                label = "P1" if t.team == "player" else "P2"
            else:
                label = ("YOU" if t.human else
                         "AI1" if t.team == "enemy" else
                         "AI2" if t.team == "enemy2" else "AI")
            self._text(label, 11, col, cx, cy - 40, bold=True, center=True, surf=ws)
            if t.shield:
                pulse = 0.5 + 0.5 * math.sin(self.time * 5)
                pygame.draw.circle(ws, C["good"], (cx, cy),
                                   22 + int(2 * pulse), 2)
            if t.carry:
                tag = "光束" if t.carry == "pierce_beam" else "导弹"
                self._text(f"[{tag}]", 11,
                           C["bad"] if t.carry == "pierce_beam" else C["accent"],
                           cx, cy + 40, bold=True, center=True, surf=ws)
            # 弹药指示：5 个小点（剩余炮弹数）
            for i in range(MAX_SHELLS):
                px = cx - (MAX_SHELLS - 1) * 5 + i * 10
                if i < t.ammo:
                    pygame.draw.circle(ws, col, (px, cy - 27), 3)
                elif i < MAX_SHELLS:
                    pygame.draw.circle(ws, C["line"], (px, cy - 27), 3, 1)

    def _draw_fx(self, ws) -> None:
        for r in self.rings:
            alpha = max(0, int(255 * (1 - r["t"] / r["life"])))
            rad = int(r["r"])
            if rad > 0:
                tmp = pygame.Surface((rad * 2 + 4, rad * 2 + 4), pygame.SRCALPHA)
                pygame.draw.circle(tmp, (*r["color"], alpha), (rad + 2, rad + 2),
                                   rad, 2)
                ws.blit(tmp, (int(r["x"] - rad - 2), int(r["y"] - rad - 2)))
        for p in self.particles:
            k = max(0.0, p["life"] / p["max_life"])
            rad = max(1, int(p["size"] * k + 0.5))
            pygame.draw.circle(ws, p["color"], (int(p["x"]), int(p["y"])), rad)
        for f in self.floaters:
            k = f["t"] / f["life"]
            self._text(f["text"], f["size"], f["color"],
                       int(f["x"]), int(f["y"] - 26 * k),
                       bold=True, center=True, surf=ws)

    # ---- HUD ----
    def _draw_hud(self) -> None:
        pygame.draw.rect(self.screen, C["panel"], (0, 0, WIN_W, HUD_H - 6))
        pygame.draw.line(self.screen, C["line"], (0, HUD_H - 6), (WIN_W, HUD_H - 6), 1)

        self._text("坦克动荡", 24, C["ink"], 20, 6, bold=True)
        self._text("TANK TURBULENCE · 五模块算法对决", 12, C["dim"], 21, 40)

        w = self.app.world
        versus = self.app.use_cases.mode == "versus"
        p_score = w.scores.get("player", 0)
        e_score = w.scores.get("enemy", 0)
        e2_score = w.scores.get("enemy2", 0)
        pill_p = pygame.Rect(258, 13, 166, 42)
        pill_e = pygame.Rect(454, 13, 150, 42)
        pygame.draw.rect(self.screen, C["player_soft"], pill_p, border_radius=12)
        pygame.draw.rect(self.screen, C["player"], pill_p, 1, border_radius=12)
        p_lab = f"玩家1 {p_score} 胜" if versus else f"玩家 {p_score} 胜"
        e_lab = f"{e_score} 胜 玩家2" if versus else f"{e_score} 胜 AI1"
        self._text(p_lab, 19, C["player"], pill_p.centerx,
                   pill_p.centery - 1, bold=True, center=True)
        self._text(":", 24, C["dim"], 438, 17, bold=True, center=True)
        pygame.draw.rect(self.screen, C["enemy_soft"], pill_e, border_radius=12)
        pygame.draw.rect(self.screen, C["enemy"], pill_e, 1, border_radius=12)
        self._text(e_lab, 19, C["enemy"], pill_e.centerx,
                   pill_e.centery - 1, bold=True, center=True)
        if not versus:
            pill_a2 = pygame.Rect(712, 13, 122, 42)
            pygame.draw.rect(self.screen, C["ally_soft"], pill_a2, border_radius=12)
            pygame.draw.rect(self.screen, C["ally"], pill_a2, 1, border_radius=12)
            self._text(f"{e2_score} 胜 AI2", 17, C["ally"], pill_a2.centerx,
                       pill_a2.centery - 1, bold=True, center=True)

        # 玩家弹药指示
        me = next((t for t in w.tanks.values() if t.human), None)
        ammo = me.ammo if me and me.alive else 0
        self._text("弹药", 12, C["dim"], 636, 16)
        for i in range(MAX_SHELLS):
            px, py = 636 + i * 14, 41
            if i < ammo:
                pygame.draw.circle(self.screen, C["player"], (px, py), 4)
            else:
                pygame.draw.circle(self.screen, C["line"], (px, py), 4, 1)

        # 右侧对局信息
        m_rect = pygame.Rect(846, 12, 70, 26)
        pygame.draw.rect(self.screen, C["panel2"], m_rect, border_radius=8)
        pygame.draw.rect(self.screen, C["line"], m_rect, 1, border_radius=8)
        self._text("双人模式" if versus else "单人模式", 13, C["ink"],
                   m_rect.centerx, m_rect.centery - 1, bold=True, center=True)
        if versus:
            self._text("无 AI · P2 A/D 转向 W/S 进退 J 开火", 13, C["dim"], m_rect.right + 12, 18, bold=True)
            line2 = (f"一击必杀淘汰 · 反弹可自伤 · 回合 #{w.round_no} · 地图 #{w.seed}")
        else:
            diff = self.app.use_cases.difficulty
            diff_col = C["accent"] if diff > 1.02 else (C["good"] if diff < 0.98 else C["dim"])
            self._text(f"AI 强度 ×{diff:.2f}", 14, diff_col, m_rect.right + 12, 16, bold=True)
            line2 = (f"一击必杀淘汰 · 反弹可自伤 · 无限对局 · "
                     f"回合 #{w.round_no} · 地图 #{w.seed}")
        self._text(line2, 12, C["dim"], 846, 43)
        if self.auto_demo:
            badge = pygame.Rect(WIN_W - 128, 12, 112, 26)
            pygame.draw.rect(self.screen, C["accent"], badge, border_radius=13)
            self._text("● 自动演示 F5", 12, C["white"], badge.centerx,
                       badge.centery - 1, bold=True, center=True)

        if versus:
            hint = ("P1 鼠标指向/左键开火  P2 A/D 原地转向 W/S 前进后退 J 开火  Esc=暂停  F1=帮助  "
                    "B=背包DP  T=Top-K  R=回放  F3=AI路径")
        else:
            hint = ("鼠标指向=车头/炮口朝向+A*寻路  左键=开火  1/2/3=切换算法  P=三算法对比  B=背包DP  "
                    "T=Top-K  I=行为树  R=回放  F3=AI路径  F5=自动演示  F1=帮助")
        self._text(self._fit(hint, 13, WIN_W - 40), 13, C["dim"], 20, 62)

    # ---- 侧栏 ----
    def _card(self, rel_x: int, rel_y: int, w: int, h: int, fill=None) -> pygame.Rect:
        rect = pygame.Rect(MAP_W + rel_x, HUD_H + rel_y, w, h)
        pygame.draw.rect(self.screen, fill or C["card"], rect, border_radius=10)
        pygame.draw.rect(self.screen, C["line"], rect, 1, border_radius=10)
        return rect

    def _mini_button(self, key: str, text: str) -> None:
        rect = self._btn_rects[key]
        hover = self._hover_btn == key
        fill = C["accent"] if hover else C["panel2"]
        col = C["white"] if hover else C["ink"]
        pygame.draw.rect(self.screen, fill, rect, border_radius=7)
        pygame.draw.rect(self.screen, C["line"] if not hover else C["accent"],
                         rect, 1, border_radius=7)
        self._text(text, 12, col, rect.centerx, rect.centery - 1,
                   bold=True, center=True)

    def _draw_sidebar(self) -> None:
        sx, sy = MAP_W, HUD_H
        pygame.draw.rect(self.screen, C["panel"],
                         (sx, HUD_H - 6, SIDE_W, WIN_H - HUD_H + 6))
        pygame.draw.line(self.screen, C["line"], (sx, HUD_H - 6), (sx, WIN_H), 1)
        self._text("算法控制台", 20, C["ink"], sx + 16, sy + 6, bold=True)
        self._text("M1–M5 实时可观测", 12, C["accent"], sx + SIDE_W - 16,
                   sy + 13, bold=True, right=True)

        # 算法切换按钮
        for i, algo in enumerate(("bfs", "dijkstra", "astar")):
            rect = self._btn_rects[f"algo:{algo}"]
            active = (self.algorithm == algo)
            hover = (self._hover_btn == f"algo:{algo}")
            if active:
                pygame.draw.rect(self.screen, C["player"], rect, border_radius=9)
                col = C["white"]
            else:
                pygame.draw.rect(self.screen, C["card"], rect, border_radius=9)
                pygame.draw.rect(self.screen, C["accent"] if hover else C["line"],
                                 rect, 1, border_radius=9)
                col = C["ink"]
            label = ("BFS", "Dijkstra", "A*")[i]
            self._text(label, 13, col, rect.centerx, rect.centery - 1,
                       bold=True, center=True)

        # 实时导航统计
        nav = self.app.use_cases.last_report.get("nav")
        if nav is not None and getattr(nav, "found", None) is not None:
            line = (f"鼠标寻路 · {nav.algorithm.upper()} · 扩展 {nav.expanded} · "
                    f"代价 {nav.cost:.0f} · {nav.elapsed_ms:.2f}ms")
        else:
            line = "移动鼠标：A* 寻路到指针最近可通行点（1/2/3 切算法）"
        self._text(self._fit(line, 12, SIDE_W - 32), 12, C["dim"], sx + 16, sy + 68)

        # ---- 三算法对比 ----
        self._card(12, 86, SIDE_W - 24, 102)
        self._text("三算法对比", 15, C["ink"], sx + 24, sy + 92, bold=True)
        self._mini_button("compare", "生成")
        report = self.app.use_cases.last_report.get("compare")
        col_x = (sx + 24, sx + 140, sx + 212, sx + SIDE_W - 18)
        if report:
            hy = sy + 117
            self._text("算法", 12, C["dim"], col_x[0], hy)
            self._text("扩展", 12, C["dim"], col_x[1], hy, right=True)
            self._text("代价", 12, C["dim"], col_x[2], hy, right=True)
            self._text("ms", 12, C["dim"], col_x[3], hy, right=True)
            for i, r in enumerate(report[:3]):
                ry = sy + 135 + i * 17
                if r.algorithm == self.algorithm:
                    pygame.draw.rect(self.screen, C["accent_soft"],
                                     (sx + 18, ry - 2, SIDE_W - 36, 17),
                                     border_radius=4)
                col = C["accent_dark"] if r.algorithm == self.algorithm else C["ink"]
                self._text(r.algorithm.upper(), 13, col, col_x[0], ry,
                           bold=r.algorithm == self.algorithm)
                self._text(str(r.expanded), 13, col, col_x[1], ry, right=True)
                self._text(f"{r.cost:.0f}", 13, col, col_x[2], ry, right=True)
                self._text(f"{r.elapsed_ms:.2f}", 13, col, col_x[3], ry, right=True)
        else:
            self._text("按 P 或点击「生成」：同一迷宫上", 12, C["dim"], sx + 24, sy + 128)
            self._text("BFS / Dijkstra / A* 扩展节点与耗时对比", 12, C["dim"],
                       sx + 24, sy + 148)

        # ---- AI 行为树 / 双人模式说明 ----
        self._card(12, 196, SIDE_W - 24, 130)
        uc = self.app.use_cases
        if uc.mode == "versus":
            self._text("双人模式 · 无 AI", 15, C["ink"], sx + 24, sy + 202, bold=True)
            self._text("P1（蓝 · 鼠标）：指针=车头/炮口 + 左键开火", 12, C["dim"],
                       sx + 24, sy + 232)
            self._text("P2（红 · 键盘）：A/D 原地转向 · W/S 前进后退 · J 发射", 12, C["dim"],
                       sx + 24, sy + 252)
            self._text("同屏实时对战 · 最后存活者胜出", 12, C["dim"],
                       sx + 24, sy + 272)
            self._text("Esc / 空格暂停 · Backspace 返回开始页", 12, C["dim"],
                       sx + 24, sy + 292)
        else:
            self._text("AI 行为树 · 双 AI 混战", 15, C["ink"], sx + 24, sy + 202, bold=True)
            agents = [t for t in self.app.world.tanks.values() if not t.human]
            agents.sort(key=lambda t: t.id)
            if not agents:
                self._text("无 AI 智能体（spawn 1 enemy 生成）", 12, C["dim"],
                           sx + 24, sy + 232)
            for i, tank in enumerate(agents[:2]):
                row_y = sy + 222 + i * 30
                col, dark = self._team_colors(tank)
                pygame.draw.circle(self.screen, col, (sx + 28, row_y + 9), 4)
                self._text(f"{tank.id} · 敌方", 13, C["ink"], sx + 38, row_y, bold=True)
                rep = uc.last_agent_report.get(tank.id, {})
                intent = rep.get("intent", "")
                if not tank.alive:
                    txt = (f"换图 {tank.respawn_in:.1f}s"
                           if self.app.world.round_resetting else "已淘汰")
                    self._text(txt, 12, C["dim"], sx + 38, row_y + 16)
                else:
                    cd = "就绪" if tank.fire_cd <= 0 else f"{tank.fire_cd:.1f}s"
                    self._text(f"弹药 {tank.ammo}/{MAX_SHELLS} · 开火冷却 {cd}",
                               12, C["dim"], sx + 38, row_y + 16)
                if intent:
                    icn = INTENT_CN.get(intent, intent)
                    icol = C[INTENT_COLOR.get(intent, "dim")]
                    badge = pygame.Rect(sx + SIDE_W - 72, row_y + 1, 52, 19)
                    pygame.draw.rect(self.screen, icol, badge, border_radius=9)
                    self._text(icn, 12, C["white"], badge.centerx, badge.centery - 1,
                               bold=True, center=True)
                else:
                    self._text("待决策…", 12, C["muted"], sx + SIDE_W - 20, row_y + 2,
                               right=True)
            self._text("开火前弹道模拟：确认先命中敌人且不自伤", 12, C["dim"],
                       sx + 24, sy + 290)
            self._text("来袭炮弹 / 强制威胁 → 撤退到安全格（A*）", 12, C["dim"],
                       sx + 24, sy + 306)

        # ---- 背包 DP（0-1 背包补给清单演示）----
        bag_card_y = 332
        self._card(12, bag_card_y, SIDE_W - 24, 108)
        self._text("背包 DP · 0-1 背包（容量 6）", 15, C["ink"],
                   sx + 24, sy + bag_card_y + 6, bold=True)
        self._mini_button("bag", "DP")
        self._text("补给清单：口粮/弹药箱/燃料/零件/医疗包", 12, C["dim"],
                   sx + 24, sy + bag_card_y + 28)
        plan = self.app.use_cases.last_report.get("bag")
        if plan is not None and getattr(plan, "dp", None):
            last = plan.dp[-1]
            maxv = max(last) or 1
            base_y = sy + bag_card_y + 74
            for c_idx, val in enumerate(last[:7]):
                bx = sx + 28 + c_idx * 42
                h = max(3, int(22 * val / maxv))
                fill = C["player"] if val == maxv else C["path_soft"]
                pygame.draw.rect(self.screen, C["panel2"], (bx, base_y - 22, 28, 22),
                                 border_radius=4)
                pygame.draw.rect(self.screen, fill, (bx, base_y - h, 28, h),
                                 border_radius=4)
                self._text(str(c_idx), 11, C["dim"], bx + 14, base_y + 3,
                           center=True)
            names = "+".join(i.kind for i in plan.chosen) or "空"
            self._text(self._fit(f"最优: {names} ({plan.value})", 12, 240, True),
                       12, C["good"], sx + 24, sy + bag_card_y + 88, bold=True)
            scope = f"重量 {plan.chosen_weight}/6"
            self._text(scope, 11, C["muted"], sx + SIDE_W - 18,
                       sy + bag_card_y + 89, right=True)
        else:
            self._text("按 B 运行 0-1 背包 DP 查看最优组合与 dp 表", 12, C["dim"],
                       sx + 24, sy + bag_card_y + 72)

        # ---- 威胁 Top-K ----
        topk_y = 446
        self._card(12, topk_y, SIDE_W - 24, 88)
        self._text("威胁 Top-K", 15, C["ink"], sx + 24, sy + topk_y + 6, bold=True)
        self._mini_button("topk", "Top-K")
        topk = self.app.use_cases.last_report.get("topk")
        if topk:
            result, method = topk
            origin = next((t for t in self.app.world.tanks.values() if t.human),
                          self.app.world.tanks_of_team("player")[0]
                          if self.app.world.tanks_of_team("player") else None)
            for i, t in enumerate(result[:3]):
                ry = sy + topk_y + 28 + i * 18
                sc = threat_score(t, origin) if origin else 0.0
                self._text(f"{i + 1}. {t.id}", 13, C["ink"], sx + 28, ry, bold=True)
                self._text(f"评分 {sc:.2f} · 格距 "
                           f"{max(1, abs(t.pos[0] - origin.pos[0]) + abs(t.pos[1] - origin.pos[1])) if origin else '-'}",
                           12, C["dim"], sx + 112, ry + 1)
            self._text(f"方法: {'最小堆' if method == 'heap' else '快排'}", 11,
                       C["muted"], sx + SIDE_W - 74, sy + topk_y + 9, right=True)
        else:
            self._text("按 T：heap 最小堆 / sort 快排 对比威胁排名", 12, C["dim"],
                       sx + 24, sy + topk_y + 36)

        # ---- 事件流 / 滑动窗口 ----
        stream_y = 540
        self._card(12, stream_y, SIDE_W - 24, 84)
        pid = self._player_id()
        dmg = self.app.use_cases.stream.damage_in_last(3.0, pid) if pid else 0.0
        self._text(f"事件流 · 近 3 秒受伤 {dmg:.0f}", 15, C["ink"],
                   sx + 24, sy + stream_y + 6, bold=True)
        bar = pygame.Rect(sx + 24, sy + stream_y + 30, SIDE_W - 48, 8)
        pygame.draw.rect(self.screen, C["panel2"], bar, border_radius=4)
        ratio = min(1.0, dmg / 100.0)
        if ratio > 0:
            pygame.draw.rect(self.screen, C["bad"] if dmg >= 30 else C["accent"],
                             (bar.x, bar.y, max(4, int(bar.width * ratio)), bar.h),
                             border_radius=4)
        logs = self.app.bus.event_log()[-2:]
        for i, ev in enumerate(logs):
            ly = sy + stream_y + 44 + i * 16
            self._text(self._fit(f"#{ev.seq} {ev.type} {ev.aggregate_id}", 12,
                                 SIDE_W - 48), 12, C["dim"], sx + 24, ly)

        foot = "F1 帮助 · F3 AI路径 · F5 演示 · M 音效 · F11 全屏"
        self._text(foot, 12, C["muted"], sx + 16, sy + 630)

    # ---- 底部命令台 ----
    def _draw_console(self) -> None:
        top = WIN_H - CMD_H
        pygame.draw.rect(self.screen, C["console_bg"], (0, top, WIN_W, CMD_H))
        pygame.draw.line(self.screen, (60, 68, 88), (0, top), (WIN_W, top), 2)
        for i, line in enumerate(self.output[-4:]):
            y = top + 9 + i * 19
            col = C["console_text"] if i == len(self.output[-4:]) - 1 else C["console_dim"]
            self._text(self._fit(line, 14, WIN_W - 40), 14, col, 20, y)

        bar = self._btn_rects["console"]
        active = self.cmd_active
        pygame.draw.rect(self.screen, C["console_bar"], bar, border_radius=8)
        pygame.draw.rect(self.screen, C["console_accent"] if active else (72, 82, 104),
                         bar, 2 if active else 1, border_radius=8)
        if active:
            caret = "▌" if int(self.time * 2.2) % 2 == 0 else ""
            self._text("/ " + self.cmd_text + caret, 15, C["console_text"],
                       bar.x + 12, bar.y + 5)
            if self.suggestions:
                sug = "Tab 补全: " + "  ".join(self.suggestions[:5])
                self._text(self._fit(sug, 13, 460), 13, C["console_accent"],
                           bar.right - 12, bar.y + 7, right=True)
        else:
            self._text("按 / 或 Enter 输入命令（Tab 补全，↑↓ 历史，help 查看全部）",
                       14, C["console_dim"], bar.x + 12, bar.y + 6)

    # ---- 浮层 ----
    def _overlay_panel(self, rect: pygame.Rect) -> None:
        self.screen.blit(self.dim_surf, (0, 0))
        pygame.draw.rect(self.screen, C["card"], rect, border_radius=16)
        pygame.draw.rect(self.screen, C["line"], rect, 1, border_radius=16)

    def _draw_help_overlay(self) -> None:
        rect = pygame.Rect(140, 185, WIN_W - 280, 500)
        self._overlay_panel(rect)
        self._text("操作与算法模块速查", 24, C["ink"], rect.x + 34, rect.y + 24, bold=True)
        self._text("按 F1 / Esc / 点击任意处关闭", 13, C["dim"],
                   rect.right - 34, rect.y + 34, right=True)
        left_x = rect.x + 34
        right_x = rect.x + rect.w // 2 + 10
        col_w = rect.w // 2 - 56
        left = [
            ("操作", [
                "鼠标指向：车头/炮口朝指针，目标取指针；被墙挡时停在第一道墙前",
                "鼠标移出窗口也继续生效（外层坐标夹回场地边缘）",
                "左键 / 按住：沿车头方向开火；子弹镜面反弹、一击必杀；炮口有碰撞体积",
                "注意：刚出膛的子弹不伤自己，反弹回来的炮弹会打死自己",
                "道具：压到红色菱形=穿墙光束（红色虚线提示弹道，左键一次性穿墙击杀）",
                "道具：压到橙色圆形=遥控导弹（左键发射后坦克不动，鼠标控导弹，30s 自动消失）",
                "道具：压到绿色盾形=护盾（持续生效，抵消一次致命伤害后消失）",
                "双人模式：P1 鼠标同上；P2 A/D 原地转向，W 前进 S 后退，J 开火（无 AI）",
                "单人模式双 AI：安全开火 + 躲弹，AI 之间也会互相攻击",
                "I 行为树 · P 三算法对比 · B 背包 DP · T Top-K · R 回放",
                "F3 AI 路径调试图层 · F5 单人自动演示（录制备份视频用）",
                "M 静音 · F11 全屏 · 空格 / Esc 暂停（暂停时 Q 退出 / Backspace 开始页）",
                "/ 或 Enter 打开命令行 · Tab 补全 · 开始页按 1/2 选模式",
                "↑↓ 历史命令 · 多命令用 ; 分隔，按优先级贪心调度",
            ]),
        ]
        right = [
            ("算法模块（M1–M5）", [
                "M4 寻路：BFS / Dijkstra / A* + FineGraph 预计算 + 路径平滑",
                "    按 P 看同图扩展节点 / 代价 / 耗时 + 地图扩散动画",
                "M3 决策：行为树（撤退>攻击>追击>巡逻）+ 0-1 背包 DP",
                "    侧栏显示 AI 意图徽章、DP 容量 0..6 条形图与最优组合",
                "M2 检索：哈希 O(1) / 自实现三路快排 / 二分 / Top-K 双方案",
                "M5 指令：Trie 前缀补全 + 贪心优先级调度（多命令 ; 分隔）",
                "M1 事件流：动态数组 / 撤销栈 / FIFO 队列 / 3 秒滑动窗口伤害",
                "无限对局：只剩最后 1 辆坦克时计 1 胜场并换新地图，直到主动退出",
                "参考 TankTrouble：白底黑线迷宫 + 连续坐标反弹子弹 + 自弹风险",
            ]),
        ]
        y = rect.y + 74
        self._text(left[0][0], 16, C["accent_dark"], left_x, y, bold=True)
        self._text(right[0][0], 16, C["accent_dark"], right_x, y, bold=True)
        y += 30
        for line in left[0][1]:
            self._text(self._fit(line, 13, col_w), 13, C["ink"], left_x, y)
            y += 25
        yr = rect.y + 104
        for line in right[0][1]:
            self._text(self._fit(line, 13, col_w), 13, C["ink"], right_x, yr)
            yr += 25

    def _draw_pause_overlay(self) -> None:
        rect = pygame.Rect(WIN_W // 2 - 270, WIN_H // 2 - 145, 540, 290)
        self._overlay_panel(rect)
        self._text("已暂停", 30, C["ink"], rect.centerx, rect.y + 52, bold=True, center=True)
        self._text("Space / Esc 继续对局", 16, C["dim"], rect.centerx,
                   rect.y + 104, center=True)
        self._text("Enter 重置胜场并换图 · Backspace 返回开始页", 15, C["dim"],
                   rect.centerx, rect.y + 138, center=True)
        self._text("Q 退出游戏", 15, C["dim"], rect.centerx, rect.y + 168, center=True)
        self._text("提示：F5 自动演示可一键录制备份视频（仅单人模式）", 14, C["accent_dark"],
                   rect.centerx, rect.y + 214, bold=True, center=True)

    def _draw_menu(self) -> None:
        """游戏开始页：选择单人模式（vs AI）或双人模式（P1 鼠标 / P2 WASD+J）。"""
        self.screen.fill(C["bg"])
        for x in range(0, WIN_W, 48):
            for y in range(0, WIN_H, 48):
                pygame.draw.circle(self.screen, (232, 228, 220), (x, y), 2)
        pygame.draw.rect(self.screen, C["panel"], (0, 0, WIN_W, 8))
        self._text("坦克动荡", 58, C["ink"], WIN_W // 2, 72, bold=True, center=True)
        self._text("TANK TURBULENCE · 五模块算法对决", 18, C["dim"],
                   WIN_W // 2, 156, center=True)
        self._text("选择游戏模式", 22, C["accent_dark"], WIN_W // 2, 210,
                   bold=True, center=True)
        hover = self._hover_btn
        specs = {
            "single": ("单人模式", "1 PLAYER · 人机对战", C["player"], C["player_soft"], [
                "P1（鼠标）：指针=车头/炮口朝向 + A* 绕墙寻路",
                "左键 / 按住：沿车头（指针）方向开火",
                "两名 AI 对手：行为树 + 安全开火 + 躲弹，AI 之间互攻",
                "最后存活者胜出并换新地图，胜场无限累计",
            ], "按 1 或点击开始"),
            "versus": ("双人模式", "2 PLAYERS · 本地同屏对战", C["enemy"], C["enemy_soft"], [
                "P1（鼠标）：与单人相同，左键开火",
                "P2（键盘）：A 逆时针 / D 顺时针原地转向 · W 前进 / S 后退 · J 发射",
                "无 AI：两名玩家同图实时对战",
                "最后存活者胜出并换新地图，胜场无限累计",
            ], "按 2 或点击开始"),
        }
        for key, rect in self.menu_rects.items():
            title, tag, col, soft, lines, foot = specs[key]
            hov = (hover == "menu:" + key) or (not hover and self.menu_sel == key)
            pygame.draw.rect(self.screen, (231, 226, 216), rect.move(0, 5),
                             border_radius=18)
            pygame.draw.rect(self.screen, C["card"], rect, border_radius=18)
            pygame.draw.rect(self.screen, col if hov else C["line"], rect,
                             3 if hov else 1, border_radius=18)
            tag_rect = pygame.Rect(rect.x + 26, rect.y + 24, 180, 24)
            pygame.draw.rect(self.screen, soft, tag_rect, border_radius=12)
            self._text(tag, 11, col, tag_rect.centerx, tag_rect.centery - 1,
                       bold=True, center=True)
            self._text(title, 32, col, rect.x + 28, rect.y + 58, bold=True)
            y = rect.y + 122
            for ln in lines:
                self._text(self._fit(ln, 14, rect.w - 56), 14, C["ink"], rect.x + 28, y)
                y += 31
            btn = pygame.Rect(rect.x + 28, rect.bottom - 70, rect.w - 56, 44)
            pygame.draw.rect(self.screen, col if hov else C["panel2"], btn,
                             border_radius=12)
            self._text(foot, 15, C["white"] if hov else C["ink"],
                       btn.centerx, btn.centery - 1, bold=True, center=True)
        self._text("←/→ 切换 · Enter 确认 · 1 单人模式 · 2 双人模式 · Esc / Q 退出",
                   14, C["dim"], WIN_W // 2, 692, center=True)
        self._text("P1 鼠标指向移动 / 左键开火 · P2 A/D 转向 W/S 进退 J 开火 · 一击必杀淘汰 · 最后存活者胜出",
                   13, C["muted"], WIN_W // 2, 728, center=True)
        self._text("坦克动荡 · 算法设计及应用期末路演 · 支持窗口缩放与 F11 全屏",
                   12, C["muted"], WIN_W // 2, 820, center=True)

    # ---- 主循环 ----
    def run(self) -> None:
        while self.handle():
            dt = min(self.clock.tick(60) / 1000.0, 0.05)
            self.update(dt)
            self.draw()
        pygame.quit()
