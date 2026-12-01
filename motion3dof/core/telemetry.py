"""Источники телеметрии: игры Assetto Corsa (shared memory) и синтетика.

Все источники отдают TelemetryFrame в единых единицах, а дальше
motion cueing уже не знает, из какой игры пришли данные.
"""
from __future__ import annotations

import ctypes
import math
import time
from dataclasses import dataclass, field

from . import ac_structs as acs
from .games import GameInfo
from .winshm import SharedMemoryView

STATUS_OFF = "off"
STATUS_LIVE = "live"
STATUS_PAUSE = "pause"
STATUS_REPLAY = "replay"

_AC_STATUS = {
    acs.AC_STATUS_OFF: STATUS_OFF,
    acs.AC_STATUS_REPLAY: STATUS_REPLAY,
    acs.AC_STATUS_LIVE: STATUS_LIVE,
    acs.AC_STATUS_PAUSE: STATUS_PAUSE,
}


@dataclass
class TelemetryFrame:
    t: float = 0.0                 # время получения, perf_counter
    packet_id: int = 0
    status: str = STATUS_OFF
    speed_kmh: float = 0.0
    gear: int = 0
    rpm: int = 0
    gas: float = 0.0
    brake: float = 0.0
    # Единые оси для ВСЕХ источников (адаптеры приводят игру к ним):
    #   acc_long > 0 — разгон,        < 0 — торможение
    #   acc_lat  > 0 — правый поворот (ускорение вправо), < 0 — левый
    #   acc_vert > 0 — вверх (знак проверяется в игре, есть «инвертировать»)
    # Проверено на AC, ACC, EVO: в сырых данных игр правый поворот даёт
    # ОТРИЦАТЕЛЬНОЕ поперечное, торможение — отрицательное продольное.
    acc_long: float = 0.0
    acc_lat: float = 0.0
    acc_vert: float = 0.0
    body_pitch: float = 0.0        # рад
    body_roll: float = 0.0         # рад
    yaw_rate: float = 0.0          # рад/с (localAngularVel[1])
    susp_travel: tuple = (0.0, 0.0, 0.0, 0.0)   # мм
    stale: bool = False            # данные перестали обновляться
    # для игр без телеметрии (косвенные признаки)
    steer: float = 0.0             # -1..1, + вправо
    nitro: bool = False
    inferred: bool = False         # True: значения оценены по вводу, а не взяты из игры


class TelemetrySource:
    name = "base"

    def open(self) -> bool:
        return True

    def read(self) -> TelemetryFrame | None:
        raise NotImplementedError

    def close(self) -> None:
        pass


class AcSharedMemorySource(TelemetrySource):
    """AC1 / ACC / AC EVO. Отличаются только префиксом имён блоков."""

    REOPEN_INTERVAL = 1.0      # с, как часто пытаться открыть блоки, пока игры нет
    STALE_TIMEOUT = 0.5        # с без нового packetId при status=LIVE -> stale

    def __init__(self, game: GameInfo):
        self.game = game
        self.name = game.title
        self._phys = SharedMemoryView(game.shm_prefix + "physics", ctypes.sizeof(acs.PhysicsPrefix))
        self._graph = SharedMemoryView(game.shm_prefix + "graphics", ctypes.sizeof(acs.GraphicsPrefix))
        self._p = acs.PhysicsPrefix()
        self._g = acs.GraphicsPrefix()
        self._last_try = 0.0
        self._last_packet = None
        self._last_packet_t = 0.0

    def open(self) -> bool:
        now = time.perf_counter()
        if self._phys.is_open and self._graph.is_open:
            return True
        if now - self._last_try < self.REOPEN_INTERVAL:
            return False
        self._last_try = now
        ok = self._phys.open() and self._graph.open()
        if not ok:
            self.close()
        return ok

    def _read_physics_consistent(self) -> None:
        # Игра пишет блок без блокировок. Копируем, затем проверяем, что
        # packetId не сменился во время копирования; иначе читаем ещё раз.
        for _ in range(3):
            self._phys.read_into(self._p)
            if self._phys.read_int32(0) == self._p.packetId:
                return

    def read(self) -> TelemetryFrame | None:
        if not self.open():
            return None
        now = time.perf_counter()
        self._read_physics_consistent()
        self._graph.read_into(self._g)
        p = self._p

        if p.packetId != self._last_packet:
            self._last_packet = p.packetId
            self._last_packet_t = now
        status = _AC_STATUS.get(self._g.status, STATUS_OFF)
        stale = status == STATUS_LIVE and (now - self._last_packet_t) > self.STALE_TIMEOUT

        return TelemetryFrame(
            t=now,
            packet_id=p.packetId,
            status=status,
            speed_kmh=p.speedKmh,
            gear=p.gear - 1,            # в AC 0=R, 1=N, 2=1-я
            rpm=p.rpms,
            gas=p.gas,
            brake=p.brake,
            acc_long=p.accG[2],
            acc_lat=-p.accG[0],         # в сырых данных правый поворот = минус
            acc_vert=p.accG[1],
            body_pitch=p.pitch,
            body_roll=p.roll,
            yaw_rate=p.localAngularVel[1],
            susp_travel=tuple(v * 1000.0 for v in p.suspensionTravel),
            stale=stale,
        )

    def close(self) -> None:
        self._phys.close()
        self._graph.close()
        self._last_packet = None


class SyntheticSource(TelemetrySource):
    """Условный «круг» без игры: разгоны, торможения, повороты, поребрики.

    Нужен, чтобы отлаживать cueing, 3D-вид и железо без запущенной игры.
    Всё детерминировано от времени, поэтому поведение повторяемо.
    """
    name = "Синтетический круг"
    LAP = 40.0  # с

    def __init__(self):
        self._t0 = time.perf_counter()
        self._packet = 0

    @staticmethod
    def _profile(t: float):
        """Возвращает (продольное g, поперечное g, поребрик 0..1) в момент t круга."""
        segs = [
            # (длительность, long_g, lat_g, kerb)
            (6.0, 0.45, 0.0, 0.0),    # разгон по прямой
            (1.6, -1.3, 0.0, 0.0),    # торможение
            (3.0, 0.1, 1.4, 0.0),     # правый поворот
            (1.0, 0.3, 0.6, 1.0),     # выход на поребрик
            (5.0, 0.4, 0.0, 0.0),     # прямая
            (1.2, -1.1, 0.0, 0.0),    # торможение
            (2.5, 0.0, -1.6, 0.0),    # левый
            (2.5, 0.0, 1.5, 0.0),     # правый (шикана)
            (0.8, 0.2, 0.0, 1.0),     # поребрик
            (7.0, 0.35, 0.0, 0.0),    # длинная прямая
            (1.8, -1.4, 0.0, 0.0),    # тяжёлое торможение
            (4.0, 0.05, -1.2, 0.0),   # длинный левый
            (3.6, 0.3, 0.0, 0.0),     # финиш
        ]
        t = t % sum(s[0] for s in segs)
        start = 0.0
        prev = (0.0, 0.0)
        for dur, lg, la, kerb in segs:
            if t < start + dur:
                # плавный переход 0.25 с от предыдущего сегмента
                k = min(1.0, (t - start) / 0.25)
                k = k * k * (3 - 2 * k)
                return (prev[0] + (lg - prev[0]) * k,
                        prev[1] + (la - prev[1]) * k,
                        kerb)
            start += dur
            prev = (lg, la)
        return 0.0, 0.0, 0.0

    def read(self) -> TelemetryFrame:
        now = time.perf_counter()
        t = now - self._t0
        lg, la, kerb = self._profile(t)
        bump = kerb * 0.35 * math.sin(2 * math.pi * 14 * t)          # дрожь поребрика 14 Гц
        road = 0.03 * math.sin(2 * math.pi * 3.1 * t) + 0.02 * math.sin(2 * math.pi * 7.3 * t)
        self._packet += 1
        susp = 40 + 8 * lg + bump * 10
        return TelemetryFrame(
            t=now,
            packet_id=self._packet,
            status=STATUS_LIVE,
            speed_kmh=120 + 60 * math.sin(2 * math.pi * t / self.LAP),
            gear=4,
            rpm=6500,
            gas=max(0.0, lg),
            brake=max(0.0, -lg),
            acc_long=lg,
            acc_lat=la,
            acc_vert=bump + road,
            body_pitch=-0.01 * lg,
            body_roll=0.01 * la,
            yaw_rate=0.3 * la,
            susp_travel=(susp - la * 5, susp + la * 5, susp - la * 5, susp + la * 5),
        )
