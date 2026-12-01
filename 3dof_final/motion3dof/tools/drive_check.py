"""Проверка нагрузок и приводной части:  python -m motion3dof.tools.drive_check

Печатает нагрузку на каждый привод, границы позы и оценку: хватит ли выбранных
двигателей NEMA17 и блока 24 В 5 А. Параметры передачи (винт/ремень) задайте ниже
или аргументами: --lead 8  или  --belt-radius 6.4"""
from __future__ import annotations

import argparse

from ..core import kinematics as kin
from ..core.config import CueingParams, Geometry
from ..core.loads import drive_report, static_loads_n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lead", type=float, default=8.0, help="ход винта за оборот, мм (T8x8 = 8)")
    ap.add_argument("--belt-radius", type=float, default=None, help="радиус шкива ремня, мм (GT2-20T ≈ 6.4)")
    ap.add_argument("--eff", type=float, default=0.4, help="КПД передачи (T8 ~0.3–0.5, шарико-винтовая ~0.9)")
    ap.add_argument("--torque", type=float, default=0.59, help="момент двигателя, Н·м (NEMA17 17HS19-2004S1 ≈ 0.59)")
    ap.add_argument("--supply", type=float, default=120.0, help="мощность блока питания, Вт")
    a = ap.parse_args()
    g, c = Geometry(), CueingParams()

    print("== Границы ==")
    print(f"Рабочий ход ПО {g.stroke:.0f} мм (±{g.stroke / 2:.1f}), механический {g.mech_stroke:.0f} мм, "
          f"резерв {g.reserve_mm:.1f} мм с каждой стороны")
    worst = kin.worst_case_stroke_mm(g, c.max_pitch, c.max_roll, c.max_heave)
    print(f"Пределы позы: pitch ±{c.max_pitch}°, roll ±{c.max_roll}°, heave ±{c.max_heave} мм -> "
          f"худший привод {worst:.1f} мм из {g.stroke / 2:.1f} мм допустимых: "
          f"{'ОК' if worst <= g.stroke / 2 + 1e-6 else 'ПРЕВЫШЕНО'}")

    print("\n== Статическая нагрузка на привод (ЦТ 50 / 60 / 70 %), Н и кгс ==")
    for kg, frac in ((g.mass_kg, 0.5), (g.mass_kg, 0.6), (g.mass_kg, 0.7), (g.max_mass_kg, 0.7)):
        loads = static_loads_n(g, kg, frac)
        print(f"{kg:.0f} кг, ЦТ {frac * 100:.0f}%: " +
              ", ".join(f"{f:.0f} Н ({f / 9.80665:.0f} кгс)" for f in loads))

    r = drive_report(g, g.max_mass_kg, 0.7, lead_mm=a.lead, efficiency=a.eff,
                     belt_radius_mm=a.belt_radius, motor_torque_nm=a.torque, supply_w=a.supply)
    kind = f"ремень, радиус {a.belt_radius} мм" if a.belt_radius else f"винт, шаг {a.lead} мм, КПД {a.eff}"
    print(f"\n== Привод: {kind} ==")
    print(f"Пиковое усилие (с ускорением 5 м/с²) на самый нагруженный привод: {r.peak_force_n:.0f} Н")
    print(f"Обороты вала на {g.max_speed:.0f} мм/с: {r.motor_rev_per_s * 60:.0f} об/мин")
    print(f"Нужный момент на валу: {r.motor_torque_nm:.2f} Н·м; доступно на скорости ~{r.torque_available_nm:.2f} Н·м "
          f"-> {'хватает' if r.torque_ok else 'НЕ ХВАТАЕТ'} (×{r.motor_torque_nm / max(r.torque_available_nm, 1e-9):.1f})")
    print(f"Механическая мощность всех приводов при движении с нагрузкой: {r.mech_power_w:.0f} Вт; "
          f"блок питания {a.supply:.0f} Вт -> {'хватает' if r.power_ok else 'НЕ ХВАТАЕТ'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
