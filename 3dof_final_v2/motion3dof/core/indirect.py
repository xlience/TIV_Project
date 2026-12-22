"""Игры без телеметрии: оценка движения по косвенным признакам.

Цепочка: ввод игрока (клавиши / руль / геймпад) + при наличии скорость и флаг
нитро из памяти игры -> простая модель автомобиля -> те же единые
величины, что и у настоящей телеметрии (TelemetryFrame, inferred=True).
Дальше работает обычный motion cueing — он не знает, откуда пришли данные.

Если из памяти игры доступна скорость, она заменяет интегрирование газа/тормоза,
а продольное ускорение берётся как производная скорости (это ближе к игре).
"""
from __future__ import annotations

import math
import time

from .config import IndirectParams
from .filters import Biquad
from .inputs import InputSampler, InputState
from .memwatch import MemoryWatcher
from .telemetry import STATUS_LIVE, STATUS_PAUSE, TelemetryFrame, TelemetrySource

G = 9.80665


class VehicleEstimator:
    def __init__(self, p: IndirectParams, fs: float = 250.0):
        self.p = p
        self.speed = 0.0              # м/с
        self._nitro_env = 0.0
        self._prev_measured: float | None = None
        self._long_lp = Biquad("lp", 5.0, fs)
        self._fs = fs
        self._t = 0.0

    def reset(self):
        self.speed = 0.0
        self._nitro_env = 0.0
        self._prev_measured = None
        self._long_lp.reset()

    def update(self, inp: InputState, dt: float, measured_kmh: float | None = None,
               nitro_on: bool = False) -> tuple[float, float, float, float]:
        """Возвращает (long_g, lat_g, vert_g, speed_kmh); lat > 0 — правый поворот."""
        p = self.p
        dt = max(1e-4, min(dt, 0.1))
        self._t += dt
        vmax = p.max_speed_kmh / 3.6

        # огибающая нитро: быстро нарастает, чуть медленнее спадает
        self._nitro_env += ((1.0 if nitro_on else 0.0) - self._nitro_env) * min(1.0, dt / (0.08 if nitro_on else 0.25))

        if measured_kmh is not None:
            v = max(0.0, measured_kmh) / 3.6
            if self._prev_measured is None:
                self._prev_measured = v
            self._long_lp.set(5.0, 1.0 / dt)
            long_g = self._long_lp((v - self._prev_measured) / dt / G)
            self._prev_measured = v
            self.speed = v
        else:
            v = self.speed
            drive = inp.throttle * p.accel_g * max(0.0, 1.0 - v / vmax)
            moving = v > 0.5
            braking = (inp.brake * p.brake_g + (p.handbrake_g if inp.handbrake else 0.0)) if moving else 0.0
            drag = p.drag_g * (v / vmax) ** 2
            long_g = drive - braking - drag + self._nitro_env * p.nitro_boost_g
            self.speed = min(vmax * 1.3, max(0.0, v + long_g * G * dt))

        speed_kmh = self.speed * 3.6
        lat_g = inp.steer * p.lat_g_max * min(1.0, speed_kmh / max(1.0, p.steer_ref_kmh))
        vert_g = self._nitro_env * p.nitro_shake_g * math.sin(2 * math.pi * p.nitro_shake_hz * self._t)
        return long_g, lat_g, vert_g, speed_kmh


class IndirectSource(TelemetrySource):
    name = "Игра без телеметрии (оценка по вводу)"

    def __init__(self, params: IndirectParams, sampler: InputSampler | None = None,
                 watcher: MemoryWatcher | None = None, clock=time.perf_counter):
        self.p = params
        self.sampler = sampler or InputSampler(params)
        self.watcher, self._clock = watcher, clock
        self.est = VehicleEstimator(params)
        self._last_t: float | None = None
        self._packet = 0
        self.last_input = InputState()
        self.last_memory = None

    def read(self) -> TelemetryFrame:
        now = self._clock()
        dt = 0.004 if self._last_t is None else now - self._last_t
        self._last_t = now

        inp = self.sampler.read(dt)
        self.last_input = inp
        mem = self.watcher.read() if (self.watcher and self.p.use_memory) else None
        self.last_memory = mem
        measured = mem.speed_kmh if mem is not None else None
        nitro = inp.nitro or bool(mem and mem.nitro)

        long_g, lat_g, vert_g, speed = self.est.update(inp, dt, measured, nitro)
        self._packet += 1
        # окно игры не активно -> «пауза»: cueing плавно уведёт платформу в нейтраль
        status = STATUS_LIVE if inp.focused else STATUS_PAUSE
        return TelemetryFrame(
            t=now, packet_id=self._packet, status=status, speed_kmh=speed,
            rpm=int(mem.rpm) if mem and mem.rpm is not None else 0,
            gas=inp.throttle, brake=inp.brake, steer=inp.steer, nitro=nitro,
            acc_long=long_g, acc_lat=lat_g, acc_vert=vert_g, inferred=True,
        )
