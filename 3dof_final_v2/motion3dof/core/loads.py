"""Нагрузки на приводы и требования к приводной части (расчёт, не измерение).

Статика: 4 опоры под жёсткой рамой статически неопределимы. Берём решение с
минимальной суммой квадратов сил (все опоры одинаково податливы) при условии
равновесия: сумма сил = вес, моменты относительно осей X и Y заданы положением ЦТ.
Это оценка для выбора привода; реальное распределение зависит от жёсткости рамы.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .config import Geometry

G = 9.80665


def cog_position_mm(g: Geometry, cog_y_mm: float = 0.0) -> tuple[float, float]:
    """ЦТ по долям базы от ПЕРЕДНЕЙ опоры (0 — перед, 1 — зад) -> координаты X, Y в мм."""
    xs = [p[0] for p in g.points()]
    front, rear = max(xs), min(xs)
    return front - g.cog_from_front * (front - rear), cog_y_mm


def static_loads_n(g: Geometry, mass_kg: float | None = None, cog_frac: float | None = None,
                   cog_y_mm: float = 0.0) -> list[float]:
    mass = g.mass_kg if mass_kg is None else mass_kg
    if cog_frac is not None:
        from dataclasses import replace
        g = replace(g, cog_from_front=cog_frac)
    pts = np.array(g.points())
    a = np.vstack([np.ones(len(pts)), pts[:, 0], pts[:, 1]])           # 3 × n
    w = mass * G
    cx, cy = cog_position_mm(g, cog_y_mm)
    b = np.array([w, w * cx, w * cy])
    return [float(v) for v in a.T @ np.linalg.solve(a @ a.T, b)]


@dataclass
class DriveReport:
    per_actuator_static_n: list
    per_actuator_peak_n: list
    peak_force_n: float
    mech_power_w: float            # сумма F*v по приводам при одновременном движении на макс. скорости
    motor_rev_per_s: float         # обороты вала для заданного шага/радиуса при макс. скорости
    motor_torque_nm: float         # момент вала для пикового усилия
    torque_available_nm: float
    torque_ok: bool
    power_ok: bool


def drive_report(g: Geometry, mass_kg: float | None = None, cog_frac: float | None = None,
                 accel_ms2: float = 5.0, lead_mm: float = 8.0, efficiency: float = 0.4,
                 belt_radius_mm: float | None = None, motor_torque_nm: float = 0.59,
                 motor_derate_at_speed: float = 0.25, supply_w: float = 120.0) -> DriveReport:
    """Хватит ли привода по моменту и мощности.

    lead_mm — ход винта за оборот; belt_radius_mm — радиус шкива (если ремень, тогда lead не нужен).
    motor_torque_nm — удерживающий момент двигателя, на скорости доступно motor_derate_at_speed от него.
    """
    static = static_loads_n(g, mass_kg, cog_frac)
    peak = [f * (1 + accel_ms2 / G) for f in static]
    v = g.max_speed / 1000.0                                           # м/с
    if belt_radius_mm:
        r = belt_radius_mm / 1000.0
        rev_s = v / (2 * math.pi * r)
        torque = max(peak) * r / max(efficiency, 1e-3)
    else:
        lead = lead_mm / 1000.0
        rev_s = v / lead
        torque = max(peak) * lead / (2 * math.pi * max(efficiency, 1e-3))
    power = sum(f * v for f in peak)
    avail = motor_torque_nm * motor_derate_at_speed
    return DriveReport(static, peak, max(peak), power, rev_s, torque, avail,
                       torque <= avail, power <= supply_w)


# ---------------------------------------------------------------- макет: что потянут имеющиеся детали
def torque_at_rpm(holding_nm: float, rpm: float, corner_rpm: float = 600.0) -> float:
    """Грубая оценка момента шагового двигателя на скорости: T0 / (1 + rpm / corner).

    Реальная кривая «момент–скорость» — в паспорте двигателя; corner_rpm подбирается по ней
    (на 24 В у NEMA17 с индуктивностью 3 мГн момент падает вдвое примерно на 600 об/мин)."""
    return holding_nm / (1.0 + max(rpm, 0.0) / corner_rpm)


def actuator_force_limit_n(speed_mm_s: float, holding_nm: float, lead_mm: float | None = None,
                           belt_radius_mm: float | None = None, efficiency: float = 0.4,
                           corner_rpm: float = 600.0) -> tuple[float, float]:
    """Максимальное усилие одного привода при заданной скорости -> (Н, об/мин вала)."""
    v = speed_mm_s / 1000.0
    if belt_radius_mm:
        r = belt_radius_mm / 1000.0
        rpm = v / (2 * math.pi * r) * 60
        return torque_at_rpm(holding_nm, rpm, corner_rpm) * efficiency / r, rpm
    lead = (lead_mm or 8.0) / 1000.0
    rpm = v / lead * 60
    return 2 * math.pi * efficiency * torque_at_rpm(holding_nm, rpm, corner_rpm) / lead, rpm


def max_supported_mass_kg(g: Geometry, speed_mm_s: float, accel_ms2: float = 2.0,
                          cog_frac: float | None = None, holding_nm: float = 0.35,
                          lead_mm: float | None = 8.0, belt_radius_mm: float | None = None,
                          efficiency: float = 0.4, corner_rpm: float = 600.0,
                          safety: float = 0.5) -> float:
    """Наибольшая масса подвижной части (рама + сиденье + нагрузка), при которой самый
    нагруженный привод ещё укладывается в `safety` от усилия двигателя (запас 2×)."""
    limit, _ = actuator_force_limit_n(speed_mm_s, holding_nm, lead_mm, belt_radius_mm,
                                      efficiency, corner_rpm)
    limit *= safety
    unit = max(static_loads_n(g, 1.0, cog_frac)) * (1 + accel_ms2 / G)      # Н на 1 кг на самом нагруженном
    return limit / unit if unit > 0 else 0.0
