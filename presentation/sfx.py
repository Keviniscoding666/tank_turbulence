"""极简程序化音效：不依赖任何音频资源文件，全部用标准库合成 WAV 后交给 pygame.mixer 播放。

若环境没有可用音频设备（如无头测试 / dummy driver），自动静默降级，不影响游戏运行。
"""
from __future__ import annotations

import io
import math
import random
import struct
import wave

import pygame

SR = 22050


def _tone(f0: float, f1: float, dur: float, vol: float = 0.5,
          shape: str = "sine", decay: float = 2.0) -> list[float]:
    n = max(1, int(SR * dur))
    out: list[float] = []
    phase = 0.0
    for i in range(n):
        k = i / (n - 1) if n > 1 else 1.0
        f = f0 + (f1 - f0) * k
        phase += 2 * math.pi * f / SR
        if shape == "sine":
            s = math.sin(phase)
        elif shape == "square":
            s = 1.0 if math.sin(phase) >= 0 else -1.0
        else:
            s = 2.0 * ((phase / (2 * math.pi)) % 1.0) - 1.0
        out.append(s * ((1.0 - k) ** decay) * vol)
    return out


def _noise(dur: float, vol: float = 0.4, decay: float = 2.5,
           smooth: float = 0.35, seed: int = 1) -> list[float]:
    rng = random.Random(seed)
    n = max(1, int(SR * dur))
    out: list[float] = []
    prev = 0.0
    for i in range(n):
        k = i / (n - 1) if n > 1 else 1.0
        raw = rng.uniform(-1.0, 1.0)
        prev = prev * (1.0 - smooth) + raw * smooth
        out.append(prev * ((1.0 - k) ** decay) * vol)
    return out


def _delay(samples: list[float], seconds: float) -> list[float]:
    return [0.0] * int(SR * seconds) + samples


def _mix(*tracks: list[float]) -> list[float]:
    n = max((len(t) for t in tracks), default=0)
    out = [0.0] * n
    for t in tracks:
        for i, v in enumerate(t):
            out[i] += v
    return [max(-1.0, min(1.0, v)) for v in out]


def _seq(*tracks: list[float]) -> list[float]:
    out: list[float] = []
    for t in tracks:
        out.extend(t)
    return out


def _to_wav(samples: list[float]) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        data = b"".join(struct.pack("<h", int(max(-1.0, min(1.0, s)) * 32767))
                        for s in samples)
        w.writeframes(data)
    return buf.getvalue()


def _build_bank() -> dict[str, list[float]]:
    bank: dict[str, list[float]] = {}
    bank["fire"] = _mix(_noise(0.03, 0.35, 3.0, 0.5, 11),
                        _tone(560, 230, 0.09, 0.38, "square", 2.4))
    bank["bounce"] = _tone(1350, 1100, 0.035, 0.35, "sine", 3.0)
    bank["hit"] = _mix(_noise(0.14, 0.5, 2.2, 0.6, 7),
                       _tone(190, 70, 0.16, 0.55, "sine", 2.0))
    bank["shield"] = _tone(920, 1400, 0.12, 0.4, "sine", 1.5)
    bank["death"] = _mix(_noise(0.36, 0.55, 1.8, 0.45, 5),
                         _tone(300, 60, 0.34, 0.45, "saw", 1.6))
    bank["pickup"] = _seq(_tone(660, 660, 0.07, 0.42, "sine", 1.5),
                          _tone(990, 990, 0.10, 0.42, "sine", 1.5))
    bank["click"] = _tone(900, 820, 0.025, 0.3, "sine", 2.0)
    bank["beep"] = _tone(620, 620, 0.07, 0.3, "square", 1.5)
    bank["win"] = _seq(*[_tone(f, f, 0.11, 0.42, "sine", 1.2)
                         for f in (523, 659, 784, 1047)])
    bank["lose"] = _seq(*[_tone(f, f, 0.16, 0.4, "sine", 1.2)
                          for f in (392, 330, 262)])
    return bank


class Sfx:
    def __init__(self):
        self.enabled = False
        self.muted = False
        self._sounds: dict[str, pygame.mixer.Sound] = {}
        try:
            if not pygame.mixer.get_init():
                pygame.mixer.pre_init(SR, -16, 1, 512)
                pygame.mixer.init()
            for name, samples in _build_bank().items():
                wav = _to_wav(samples)
                self._sounds[name] = pygame.mixer.Sound(file=io.BytesIO(wav))
            self.enabled = True
        except Exception:
            self.enabled = False

    def play(self, name: str, volume: float = 0.6) -> None:
        if not self.enabled or self.muted:
            return
        snd = self._sounds.get(name)
        if snd is None:
            return
        try:
            snd.set_volume(max(0.0, min(1.0, volume)))
            snd.play()
        except Exception:
            pass

    def toggle_mute(self) -> bool:
        self.muted = not self.muted
        return self.muted
