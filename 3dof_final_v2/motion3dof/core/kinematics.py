"""Кинематика 3DOF-платформы с 4 вертикальными линейными приводами.

Модель: верхняя рама поворачивается вокруг начала координат
(pitch вокруг Y, roll вокруг X) и поднимается на heave. Приводы
закреплены в точках (x_i, y_i) рамы и толкают её строго вертикально.
Горизонтальный сдвиг точек при наклоне (доли мм при углах до 10°)
не учитываем: для этой конструкции на шарнирах этого достаточно.
Точную модель под реальную конструкцию можно добавить по чертежу.

На выход идёт нормированная позиция 0..1 (0.5 — середина рабочего хода `stroke`),
её поймёт любая прошивка независимо от датчика (энкодер, шаги, концевики).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .config import Geometry
from .cueing import Pose


def rotation(pose: Pose) -> np.ndarray:
    """R = Ry(-pitch) @ Rx(roll): pitch>0 поднимает нос (+X), roll>0 — левый борт (+Y)."""
    p, r = math.radians(pose.pitch), math.radians(pose.roll)
    cp, sp, cr, sr = math.cos(p), math.sin(p), math.cos(r), math.sin(r)
    ry = np.array([[cp, 0, -sp], [0, 1, 0], [sp, 0, cp]])
    rx = np.array([[1, 0, 0], [0, cr, -sr], [0, sr, cr]])
    return ry @ rx


def transform_points(pts: np.ndarray, pose: Pose, neutral_height: float) -> np.ndarray:
    """Точки рамы (N×3, мм, система рамы) -> мировые координаты."""
    out = pts @ rotation(pose).T
    out[:, 2] += neutral_height + pose.heave
    return out


@dataclass
class ActuatorState:
    offset_mm: float      # вертикальное смещение точки крепления от нейтрали
    normalized: float     # 0..1, 0.5 = нейтраль
    saturated: bool       # цель вне хода привода (ограничена)


def actuator_range_mm(g: Geometry) -> float:
    """Половина вертикального хода точки крепления."""
    return g.stroke / 2


def inverse(pose: Pose, g: Geometry) -> list[ActuatorState]:
    pts = np.array([[x, y, 0.0] for x, y in g.points()])
    world = transform_points(pts, pose, g.neutral_height)
    res = []
    for z in world[:, 2]:
        e = float(z - g.neutral_height)
        n = 0.5 + e / g.stroke
        sat = n < 0.0 or n > 1.0
        res.append(ActuatorState(e, min(1.0, max(0.0, n)), sat))
    return res


def normalized_to_offset(n: float, g: Geometry) -> float:
    return (n - 0.5) * g.stroke


def _plane_matrix(g: Geometry) -> np.ndarray:
    return np.array([[1.0, x, y] for x, y in g.points()])


def forward(normalized: list[float], g: Geometry) -> Pose:
    """Положения приводов -> поза рамы (плоскость через точки, МНК при 4 приводах).

    z_i = h + x_i*sin(p) + y_i*sin(r)*cos(p)  — точная формула для R выше.
    При 4 приводах плоскость подбирается методом наименьших квадратов: если
    приводы «спорят» (скручивание рамы), невязку показывает plane_error_mm().
    """
    n = g.n
    z = np.array([normalized_to_offset(v, g) for v in normalized[:n]])
    try:
        h, sp, b = np.linalg.lstsq(_plane_matrix(g), z, rcond=None)[0]
    except np.linalg.LinAlgError:
        return Pose()
    sp = max(-1.0, min(1.0, sp))
    cp = math.cos(math.asin(sp))
    sr = max(-1.0, min(1.0, b / cp)) if cp > 1e-9 else 0.0
    return Pose(math.degrees(math.asin(sp)), math.degrees(math.asin(sr)), float(h))


def plane_error_mm(normalized: list[float], g: Geometry) -> float:
    """Наибольшее отклонение точки крепления от общей плоскости.

    Для 4 приводов это «скручивание» рамы: чем больше, тем сильнее нагрузка на
    шарниры и рамы. Большое значение = приводы не согласованы (например, один
    отстаёт или упёрся в предел хода)."""
    a = _plane_matrix(g)
    z = np.array([normalized_to_offset(v, g) for v in normalized[:g.n]])
    sol = np.linalg.lstsq(a, z, rcond=None)[0]
    return float(np.max(np.abs(z - a @ sol)))


def geometry_is_valid(g: Geometry) -> bool:
    """Точки не лежат на одной прямой (плоскость определена однозначно)."""
    return int(np.linalg.matrix_rank(_plane_matrix(g), tol=1.0)) == 3


def worst_case_stroke_mm(g: Geometry, max_pitch: float, max_roll: float, max_heave: float) -> float:
    """Наибольшее отклонение любого привода при одновременных крайних pitch, roll и heave.

    Если результат <= stroke/2, ни одна комбинация пределов позы не выводит привод за
    рабочий ход, и «мягкий» предел позы заведомо безопасен для приводов."""
    worst = 0.0
    for sp in (-1, 1):
        for sr in (-1, 1):
            for sh in (-1, 1):
                pose = Pose(sp * max_pitch, sr * max_roll, sh * max_heave)
                for a in inverse(pose, g):
                    worst = max(worst, abs(a.offset_mm))
    return worst
