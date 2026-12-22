"""Все настраиваемые параметры. Сохраняются в JSON.

Поля с метаданными `label`/`unit`/`min`/`max` GUI превращает в форму
автоматически, поэтому новый параметр добавляется только здесь.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path


def P(default, label, unit="", lo=None, hi=None, step=None, choices=None):
    return field(default=default, metadata=dict(label=label, unit=unit, min=lo, max=hi,
                                                 step=step, choices=choices))


@dataclass
class Geometry:
    """Геометрия платформы. Координаты: X вперёд, Y влево, Z вверх, мм.
    Начало координат — центр поворота (pitch/roll) в плоскости крепления
    приводов к раме. Привод 1 — перед-лево, 2 — перед-право, 3 — зад-лево, 4 — зад-право.

    Значения по умолчанию — из спецификации платформы: рама 1350×580 мм, 4 линейных привода,
    механический ход 250 мм, рабочий ход ПО 225 мм (резерв по 12.5 мм с каждой стороны),
    скорость 500 мм/с, масса 220 кг (предельная 250 кг), ЦТ на 60 % базы от передней опоры.
    ТОЧКИ КРЕПЛЕНИЯ — ДОПУЩЕНИЕ (отступ от краёв рамы): уточнить по чертежу."""
    a1_x: float = P(600.0, "Привод 1: X", "мм", -2000, 2000, 10)
    a1_y: float = P(250.0, "Привод 1: Y", "мм", -2000, 2000, 10)
    a2_x: float = P(600.0, "Привод 2: X", "мм", -2000, 2000, 10)
    a2_y: float = P(-250.0, "Привод 2: Y", "мм", -2000, 2000, 10)
    a3_x: float = P(-600.0, "Привод 3: X", "мм", -2000, 2000, 10)
    a3_y: float = P(250.0, "Привод 3: Y", "мм", -2000, 2000, 10)
    a4_x: float = P(-600.0, "Привод 4: X", "мм", -2000, 2000, 10)
    a4_y: float = P(-250.0, "Привод 4: Y", "мм", -2000, 2000, 10)
    neutral_height: float = P(350.0, "Высота рамы в нейтрали (для 3D)", "мм", 50, 2000, 10)
    stroke: float = P(225.0, "Рабочий ход (задаётся ПО)", "мм", 10, 1000, 5)
    mech_stroke: float = P(250.0, "Механический ход (до упоров)", "мм", 10, 1000, 5)
    max_speed: float = P(500.0, "Целевая скорость привода", "мм/с", 10, 2000, 10)
    plate_length: float = P(1350.0, "Рама: длина", "мм", 200, 3000, 10)
    plate_width: float = P(580.0, "Рама: ширина", "мм", 200, 2000, 10)
    mass_kg: float = P(220.0, "Расчётная масса (с пилотом)", "кг", 10, 1000, 5)
    max_mass_kg: float = P(250.0, "Предельная масса", "кг", 10, 1000, 5)
    cog_from_front: float = P(0.60, "ЦТ: доля базы от передней опоры", "", 0.3, 0.8, 0.01)

    @property
    def n(self) -> int:
        return 4

    @property
    def reserve_mm(self) -> float:
        """Резерв хода с каждой стороны между рабочим ходом ПО и механическими упорами."""
        return (self.mech_stroke - self.stroke) / 2

    def points(self):
        pts = [(self.a1_x, self.a1_y), (self.a2_x, self.a2_y),
               (self.a3_x, self.a3_y), (self.a4_x, self.a4_y)]
        return pts[:self.n]


@dataclass
class CueingParams:
    intensity: float = P(1.0, "Общая интенсивность", "×", 0, 3, 0.05)
    # продольное ускорение -> pitch
    surge_tilt: float = P(6.0, "Разгон/торможение: наклон", "°/g", 0, 30, 0.5)
    surge_onset: float = P(4.0, "Разгон/торможение: толчок", "°/g", 0, 30, 0.5)
    # поперечное ускорение -> roll
    sway_tilt: float = P(6.0, "Поворот: наклон", "°/g", 0, 30, 0.5)
    sway_onset: float = P(3.0, "Поворот: толчок", "°/g", 0, 30, 0.5)
    # вертикаль -> heave
    heave_gain: float = P(25.0, "Вертикаль: от ускорения", "мм/g", 0, 200, 1)
    susp_gain: float = P(0.4, "Вертикаль: от подвески", "мм/мм", 0, 5, 0.05)
    body_angle_gain: float = P(0.0, "Углы кузова из игры (с уклоном трассы)", "×", 0, 2, 0.05)
    # фильтры
    tilt_lp_hz: float = P(1.0, "Наклон: срез НЧ", "Гц", 0.1, 10, 0.1)
    onset_hp_hz: float = P(0.6, "Толчок: срез ВЧ (washout)", "Гц", 0.05, 10, 0.05)
    heave_hp_hz: float = P(0.8, "Вертикаль: срез ВЧ (washout)", "Гц", 0.05, 10, 0.05)
    tilt_rate_limit: float = P(20.0, "Наклон: макс. скорость", "°/с", 1, 200, 1)
    output_lp_hz: float = P(15.0, "Сглаживание выхода", "Гц", 1, 100, 1)
    # ограничения позы
    max_pitch: float = P(5.0, "Предел pitch", "°", 0.5, 30, 0.5)
    max_roll: float = P(8.0, "Предел roll", "°", 0.5, 30, 0.5)
    max_heave: float = P(25.0, "Предел heave", "мм", 1, 300, 1)
    fade_time: float = P(1.0, "Плавный вход/выход", "с", 0.1, 10, 0.1)
    # знаки осей игры (проверяются на вкладке «Тест» и в игре)
    invert_surge: bool = P(False, "Инвертировать продольное")
    invert_sway: bool = P(False, "Инвертировать поперечное")
    invert_heave: bool = P(False, "Инвертировать вертикальное")


@dataclass
class DeviceConfig:
    kind: str = P("sim", "Контроллер платформы", choices=["sim", "serial", "fr_actuator"])
    port: str = P("COM3", "COM-порт")
    baud: int = P(921600, "Скорость", "бод", 9600, 4_000_000, 1)


@dataclass
class IndirectParams:
    """Игры БЕЗ телеметрии (например Need for Speed: Underground 2).

    Движение оценивается по косвенным признакам: клавиши/руль/педали, скорость
    из памяти игры (если настроена), нитро (клавиша, память или звук)."""
    process_name: str = P("speed2.exe", "Процесс игры (.exe)")
    only_when_focused: bool = P(True, "Реагировать, только когда окно игры активно")
    input_device: str = P("keyboard", "Устройство ввода", choices=["keyboard", "wheel", "gamepad"])
    key_throttle: str = P("UP", "Клавиша: газ")
    key_brake: str = P("DOWN", "Клавиша: тормоз")
    key_left: str = P("LEFT", "Клавиша: руль влево")
    key_right: str = P("RIGHT", "Клавиша: руль вправо")
    key_handbrake: str = P("SPACE", "Клавиша: ручник")
    key_nitro: str = P("N", "Клавиша: нитро")
    wheel_id: int = P(0, "Руль: номер устройства (0 — первое)", "", 0, 15, 1)
    steer_axis: int = P(0, "Руль: ось поворота (0=X 1=Y 2=Z 3=R 4=U 5=V)", "", 0, 5, 1)
    throttle_axis: int = P(-1, "Руль: ось газа (-1 — нет)", "", -1, 5, 1)
    brake_axis: int = P(-1, "Руль: ось тормоза (-1 — нет)", "", -1, 5, 1)
    invert_steer: bool = P(False, "Руль: инвертировать поворот")
    invert_throttle: bool = P(False, "Руль: инвертировать газ")
    invert_brake: bool = P(False, "Руль: инвертировать тормоз")
    steer_deadzone: float = P(0.03, "Руль: мёртвая зона", "доля", 0.0, 0.5, 0.01)
    key_steer_rate: float = P(3.0, "Клавиатура: скорость поворота руля", "1/с", 0.5, 20, 0.5)
    key_center_rate: float = P(5.0, "Клавиатура: возврат руля в центр", "1/с", 0.5, 20, 0.5)
    key_pedal_rate: float = P(4.0, "Клавиатура: нарастание газа/тормоза", "1/с", 0.5, 20, 0.5)
    max_speed_kmh: float = P(250.0, "Модель: максимальная скорость", "км/ч", 50, 500, 5)
    accel_g: float = P(0.55, "Модель: разгон на малой скорости", "g", 0.05, 2, 0.05)
    brake_g: float = P(1.0, "Модель: торможение", "g", 0.1, 3, 0.05)
    drag_g: float = P(0.12, "Модель: сопротивление на максимуме", "g", 0.0, 1, 0.01)
    lat_g_max: float = P(1.1, "Модель: боковое ускорение при полном руле", "g", 0.1, 3, 0.05)
    steer_ref_kmh: float = P(70.0, "Модель: скорость, с которой руль даёт максимум", "км/ч", 10, 200, 5)
    handbrake_g: float = P(0.35, "Модель: торможение ручником", "g", 0, 2, 0.05)
    nitro_boost_g: float = P(0.35, "Нитро: добавка ускорения", "g", 0, 2, 0.05)
    nitro_shake_g: float = P(0.2, "Нитро: тряска (амплитуда)", "g", 0, 1, 0.05)
    nitro_shake_hz: float = P(16.0, "Нитро: частота тряски", "Гц", 3, 40, 1)
    use_memory: bool = P(True, "Брать данные из памяти игры (если настроены адреса)")


@dataclass
class FrActuatorConfig:
    """Один реальный актуатор на NodeMCU (прошивка ACEVO_Motion). Нейтраль и крайние точки заданы
    прошивкой (15.10 мм, ход 0…30.20 мм) и здесь НЕ настраиваются."""
    slot: int = P(2, "Номер привода модели (1–4; 2 = правый передний)", "", 1, 4, 1)
    invert: bool = P(False, "Инвертировать направление (если актуатор идёт в обратную сторону от 3D-модели)")
    gain: float = P(1.0, "Усиление хода (1.0 = тот же ход в долях, что у привода в 3D-модели)", "×", 0.1, 4.0, 0.1)
    est_speed: float = P(80.0, "Скорость расчётного положения для 3D (прошивка положения не сообщает; её максимум ≈82)", "мм/с", 10, 300, 10)
    deadband: float = P(0.12, "Мёртвая зона команд (меньшие изменения цели не отправляются)", "мм", 0.0, 2.0, 0.02)


CONFIG_VERSION = 3   # v2: знаки осей; v3: геометрия и пределы по спецификации платформы


@dataclass
class AppConfig:
    geometry: Geometry = field(default_factory=Geometry)
    cueing: CueingParams = field(default_factory=CueingParams)
    device: DeviceConfig = field(default_factory=DeviceConfig)
    indirect: IndirectParams = field(default_factory=IndirectParams)
    fr: FrActuatorConfig = field(default_factory=FrActuatorConfig)
    # адреса памяти для игр без телеметрии: [{label, address, type, role, scale}]
    watches: list = field(default_factory=list)
    loop_hz: int = 250
    config_version: int = CONFIG_VERSION


def config_path() -> Path:
    if sys.platform == "win32" and os.environ.get("APPDATA"):
        base = Path(os.environ["APPDATA"]) / "Motion3DOF"
    else:
        base = Path.home() / ".config" / "motion3dof"
    base.mkdir(parents=True, exist_ok=True)
    return base / "config.json"


def _fill(dc_cls, data: dict):
    obj = dc_cls()
    for f in fields(dc_cls):
        if f.name in data:
            setattr(obj, f.name, data[f.name])
    return obj


def load_config(path: Path | None = None) -> AppConfig:
    path = path or config_path()
    if not path.exists():
        return AppConfig()
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return AppConfig()
    cfg = AppConfig(
        geometry=_fill(Geometry, d.get("geometry", {})),
        cueing=_fill(CueingParams, d.get("cueing", {})),
        device=_fill(DeviceConfig, d.get("device", {})),
        indirect=_fill(IndirectParams, d.get("indirect", {})),
        fr=_fill(FrActuatorConfig, d.get("fr", {})),
    )
    cfg.watches = [w for w in d.get("watches", []) if isinstance(w, dict)]
    cfg.loop_hz = int(d.get("loop_hz", cfg.loop_hz))
    if int(d.get("config_version", 1)) < 2:
        # Старый файл: знаки осей были определены иначе, а флаги «инвертировать»
        # подбирались под них. Сбрасываем их, остальное сохраняем.
        c = CueingParams()
        cfg.cueing.invert_surge, cfg.cueing.invert_sway, cfg.cueing.invert_heave = (
            c.invert_surge, c.invert_sway, c.invert_heave)
        cfg.cueing.body_angle_gain = c.body_angle_gain
        cfg.migrated = True
    if int(d.get("config_version", 1)) < 3:
        # геометрия и пределы позы — теперь по спецификации платформы (старые были заглушками)
        cfg.geometry = Geometry()
        c = CueingParams()
        cfg.cueing.max_pitch, cfg.cueing.max_roll, cfg.cueing.max_heave = c.max_pitch, c.max_roll, c.max_heave
        cfg.migrated = True
    cfg.config_version = CONFIG_VERSION
    return cfg


def save_config(cfg: AppConfig, path: Path | None = None) -> Path:
    path = path or config_path()
    path.write_text(json.dumps(asdict(cfg), ensure_ascii=False, indent=2), encoding="utf-8")
    return path
