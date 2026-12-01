"""Дискретные фильтры для motion cueing (фиксированный шаг dt)."""
from __future__ import annotations

import math


class Biquad:
    """Фильтр 2-го порядка (Баттерворт, Q=0.707) по формулам RBJ Audio EQ Cookbook."""

    def __init__(self, kind: str, fc: float, fs: float, q: float = 0.7071):
        self.kind, self.q = kind, q
        self.set(fc, fs)
        self.reset()

    def set(self, fc: float, fs: float):
        fc = max(1e-3, min(fc, fs * 0.45))
        w0 = 2 * math.pi * fc / fs
        cw, sw = math.cos(w0), math.sin(w0)
        alpha = sw / (2 * self.q)
        if self.kind == "lp":
            b0, b1, b2 = (1 - cw) / 2, 1 - cw, (1 - cw) / 2
        elif self.kind == "hp":
            b0, b1, b2 = (1 + cw) / 2, -(1 + cw), (1 + cw) / 2
        else:
            raise ValueError(self.kind)
        a0, a1, a2 = 1 + alpha, -2 * cw, 1 - alpha
        self.b0, self.b1, self.b2 = b0 / a0, b1 / a0, b2 / a0
        self.a1, self.a2 = a1 / a0, a2 / a0

    def reset(self, value: float = 0.0):
        # стационарное состояние для входа value (для ВЧ выход 0)
        self.x1 = self.x2 = value
        self.y1 = self.y2 = value if self.kind == "lp" else 0.0

    def __call__(self, x: float) -> float:
        y = (self.b0 * x + self.b1 * self.x1 + self.b2 * self.x2
             - self.a1 * self.y1 - self.a2 * self.y2)
        self.x2, self.x1 = self.x1, x
        self.y2, self.y1 = self.y1, y
        return y


class RateLimiter:
    def __init__(self, max_rate: float, dt: float):
        self.max_step = max_rate * dt
        self.y = 0.0

    def __call__(self, x: float) -> float:
        d = max(-self.max_step, min(self.max_step, x - self.y))
        self.y += d
        return self.y


def soft_limit(x: float, limit: float) -> float:
    """Плавное насыщение: линейно около нуля, асимптотически к ±limit."""
    if limit <= 0:
        return 0.0
    return limit * math.tanh(x / limit)
