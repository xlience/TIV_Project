"""Motion cueing: телеметрия машины -> поза платформы (pitch, roll, heave).

Схема по каждой оси:
    продольное ускорение --LP--> длительный наклон (tilt coordination, с ограничением скорости)
                         --HP--> короткий толчок (onset), который сам уходит в ноль (washout)
    pitch = soft_limit(tilt + onset + уклон дороги)
Аналогично поперечное -> roll. Вертикаль: ВЧ от вертикального ускорения
и от среднего хода подвески -> heave.

Знаки: pitch > 0 — нос вверх (спина «вдавливается» при разгоне),
roll > 0 — левый борт вверх, heave > 0 — вверх.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .config import CueingParams
from .filters import Biquad, RateLimiter, soft_limit
from .telemetry import STATUS_LIVE, TelemetryFrame


@dataclass
class Pose:
    pitch: float = 0.0   # градусы
    roll: float = 0.0    # градусы
    heave: float = 0.0   # мм

    def scaled(self, k: float) -> "Pose":
        return Pose(self.pitch * k, self.roll * k, self.heave * k)


class MotionCueing:
    def __init__(self, params: CueingParams, fs: float):
        self.fs = fs
        self.dt = 1.0 / fs
        self.fade = 0.0
        self.configure(params)

    def configure(self, p: CueingParams):
        """Применить параметры. Если фильтры уже есть — меняем только
        коэффициенты, сохраняя состояние, чтобы правка настроек во время
        езды не давала рывка."""
        self.p = p
        fs = self.fs
        if hasattr(self, "surge_lp"):
            for f, fc in ((self.surge_lp, p.tilt_lp_hz), (self.sway_lp, p.tilt_lp_hz),
                          (self.surge_hp, p.onset_hp_hz), (self.sway_hp, p.onset_hp_hz),
                          (self.heave_hp, p.heave_hp_hz), (self.susp_hp, p.heave_hp_hz),
                          *((o, p.output_lp_hz) for o in self.out)):
                f.set(fc, fs)
            self.pitch_rl.max_step = p.tilt_rate_limit * self.dt
            self.roll_rl.max_step = p.tilt_rate_limit * self.dt
            return
        self._build(p)

    def _build(self, p: CueingParams):
        fs = self.fs
        self.surge_lp = Biquad("lp", p.tilt_lp_hz, fs)
        self.surge_hp = Biquad("hp", p.onset_hp_hz, fs)
        self.sway_lp = Biquad("lp", p.tilt_lp_hz, fs)
        self.sway_hp = Biquad("hp", p.onset_hp_hz, fs)
        self.heave_hp = Biquad("hp", p.heave_hp_hz, fs)
        self.susp_hp = Biquad("hp", p.heave_hp_hz, fs)
        self.body_pitch_lp = Biquad("lp", 0.5, fs)
        self.body_roll_lp = Biquad("lp", 0.5, fs)
        self.pitch_rl = RateLimiter(p.tilt_rate_limit, self.dt)
        self.roll_rl = RateLimiter(p.tilt_rate_limit, self.dt)
        self.out = [Biquad("lp", p.output_lp_hz, fs) for _ in range(3)]

    def reset(self):
        """Сброс при смене источника/машины, чтобы не было скачка."""
        self._build(self.p)
        self.fade = 0.0

    def update(self, fr: TelemetryFrame | None, enabled: bool = True) -> Pose:
        p = self.p
        active = enabled and fr is not None and fr.status == STATUS_LIVE and not fr.stale
        # плавный вход/выход: при паузе, загрузке, вылете игры поза уходит в ноль
        step = self.dt / max(p.fade_time, 1e-3)
        self.fade = min(1.0, self.fade + step) if active else max(0.0, self.fade - step)

        if fr is None or not active:
            raw = Pose()
        else:
            a_long = -fr.acc_long if p.invert_surge else fr.acc_long
            a_lat = -fr.acc_lat if p.invert_sway else fr.acc_lat
            a_vert = -fr.acc_vert if p.invert_heave else fr.acc_vert

            # тормоз (a_long < 0) -> нос вниз; разгон -> нос вверх
            tilt_p = self.pitch_rl(p.surge_tilt * self.surge_lp(a_long))
            onset_p = p.surge_onset * self.surge_hp(a_long)
            # правый поворот: центробежная сила влево -> тело прижимает к левому
            # борту; имитируем, опуская левый борт (roll < 0 при a_lat > 0)
            tilt_r = self.roll_rl(-p.sway_tilt * self.sway_lp(a_lat))
            onset_r = -p.sway_onset * self.sway_hp(a_lat)

            body_p = math.degrees(self.body_pitch_lp(fr.body_pitch)) * p.body_angle_gain
            body_r = math.degrees(self.body_roll_lp(fr.body_roll)) * p.body_angle_gain

            susp_avg = sum(fr.susp_travel) / 4.0
            heave = p.heave_gain * self.heave_hp(a_vert) + p.susp_gain * self.susp_hp(susp_avg)

            raw = Pose(tilt_p + onset_p + body_p, tilt_r + onset_r + body_r, heave)

        k = p.intensity * self.fade
        pose = Pose(
            soft_limit(raw.pitch * k, p.max_pitch),
            soft_limit(raw.roll * k, p.max_roll),
            soft_limit(raw.heave * k, p.max_heave),
        )
        return Pose(self.out[0](pose.pitch), self.out[1](pose.roll), self.out[2](pose.heave))
