"""Проверка нагрузок и приводной части.

  python -m motion3dof.tools.drive_check            полноразмерная платформа (справочно: почему NEMA17 не хватает)
  python -m motion3dof.tools.drive_check --model    МАКЕТ: что потянут имеющиеся детали, шаги/с, границы позы

Параметры передачи: --lead 8 (винт, мм за оборот) или --belt-radius 6.4 (ремень, мм)."""
from __future__ import annotations

import argparse

from ..core import kinematics as kin
from ..core.config import CueingParams, Geometry
from ..core.loads import drive_report, static_loads_n


# Предлагаемые параметры макета (подтвердить по чертежу; те же значения вносятся в «Настройки»)
MODEL_GEOMETRY = dict(a1_x=200.0, a1_y=125.0, a2_x=200.0, a2_y=-125.0, a3_x=-200.0, a3_y=125.0,
                      a4_x=-200.0, a4_y=-125.0, stroke=80.0, mech_stroke=100.0, max_speed=100.0,
                      plate_length=450.0, plate_width=300.0, mass_kg=5.0, max_mass_kg=6.0,
                      cog_from_front=0.6)
MODEL_LIMITS = dict(max_pitch=5.0, max_roll=6.0, max_heave=8.0)
MODEL_HOLDING_NM = 0.35      # NEMA17 17HS19-2004S1 (0.59 Н·м) при токе драйвера 1.2 А RMS (≈ 60 % номинала)


def model_report() -> int:
    from dataclasses import replace
    from ..core.loads import actuator_force_limit_n, max_supported_mass_kg
    g = replace(Geometry(), **MODEL_GEOMETRY)
    c = replace(CueingParams(), **MODEL_LIMITS)
    print("== МАКЕТ: границы ==")
    print(f"Опоры ±{g.a1_x:.0f} × ±{g.a1_y:.0f} мм; рабочий ход {g.stroke:.0f} мм (±{g.stroke / 2:.0f}), "
          f"механический {g.mech_stroke:.0f} мм, резерв {g.reserve_mm:.0f} мм с каждой стороны")
    worst = kin.worst_case_stroke_mm(g, c.max_pitch, c.max_roll, c.max_heave)
    print(f"Пределы позы: pitch ±{c.max_pitch}°, roll ±{c.max_roll}°, heave ±{c.max_heave} мм -> "
          f"худший привод {worst:.1f} мм из {g.stroke / 2:.1f} мм: {'ОК' if worst <= g.stroke / 2 else 'ПРЕВЫШЕНО'}")
    print(f"\n== Что потянут NEMA17 17HS19-2004S1 + TMC2130 (1.2 А RMS, ~{MODEL_HOLDING_NM} Н·м), БП 24 В ==")
    print("Максимальная масса ПОДВИЖНОЙ части (рама + сиденье + нагрузка) с запасом 2×, ЦТ 60 %, ускорение 2 м/с²")
    options = (("винт T8, шаг 8 мм", dict(lead_mm=8.0, belt_radius_mm=None, efficiency=0.4)),
               ("винт T8, шаг 4 мм", dict(lead_mm=4.0, belt_radius_mm=None, efficiency=0.35)),
               ("винт T8, шаг 2 мм", dict(lead_mm=2.0, belt_radius_mm=None, efficiency=0.3)),
               ("ремень GT2, шкив 20T", dict(lead_mm=None, belt_radius_mm=6.37, efficiency=0.9)))
    speeds = (30, 60, 100, 150, 200)
    print(f"{'Передача':<22}" + "".join(f"{v:>9} мм/с" for v in speeds))
    for name, kw in options:
        row = "".join(f"{max_supported_mass_kg(g, v, 2.0, g.cog_from_front, MODEL_HOLDING_NM, **kw):>7.1f} кг" for v in speeds)
        print(f"{name:<22}{row}")
    print("\n== Частота шагов на двигатель при скорости 100 мм/с (винт T8, шаг 8 мм) ==")
    f, rpm = actuator_force_limit_n(100, MODEL_HOLDING_NM, 8.0, None, 0.4)
    full = rpm / 60 * 200
    for micro in (8, 16):
        print(f"микрошаг 1/{micro}: {full * micro / 1000:.0f} кГц на двигатель, {4 * full * micro / 1000:.0f} кГц на все четыре; "
              f"усилие привода ≈{f:.0f} Н, {rpm:.0f} об/мин")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lead", type=float, default=8.0, help="ход винта за оборот, мм (T8x8 = 8)")
    ap.add_argument("--belt-radius", type=float, default=None, help="радиус шкива ремня, мм (GT2-20T ≈ 6.4)")
    ap.add_argument("--eff", type=float, default=0.4, help="КПД передачи (T8 ~0.3–0.5, шарико-винтовая ~0.9)")
    ap.add_argument("--torque", type=float, default=0.59, help="момент двигателя, Н·м (NEMA17 17HS19-2004S1 ≈ 0.59)")
    ap.add_argument("--supply", type=float, default=120.0, help="мощность блока питания, Вт")
    ap.add_argument("--model", action="store_true", help="расчёт для МАКЕТА (см. docs/HARDWARE.md)")
    a = ap.parse_args()
    if a.model:
        return model_report()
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
