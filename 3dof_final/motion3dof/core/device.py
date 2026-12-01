"""Устройства платформы: симулятор (без железа) и ESP32 по USB-Serial.

Оба реализуют один интерфейс, поэтому движок и GUI не знают,
подключена ли настоящая платформа.
"""
from __future__ import annotations

import threading
import time

from . import protocol as pr


class PlatformDevice:
    name = "base"

    def connect(self) -> bool: return True
    def disconnect(self) -> None: pass
    def set_targets(self, targets: list[float]) -> None: raise NotImplementedError
    def update(self, dt: float) -> None: pass
    def start_homing(self) -> None: raise NotImplementedError
    def enable(self) -> None: pass
    def estop(self) -> None: raise NotImplementedError

    @property
    def positions(self) -> list[float]: raise NotImplementedError
    @property
    def state(self) -> int: raise NotImplementedError
    @property
    def flags(self) -> int: return 0
    @property
    def homing_progress(self) -> int: return 0
    @property
    def connected(self) -> bool: return True
    # результат калибровки: на каждый привод (min, max) в единицах датчика
    calibration: list | None = None


class SimulatedPlatform(PlatformDevice):
    """Модель приводов: ограничение скорости + небольшое запаздывание.

    Скорость задаётся как доля полного хода в секунду, поэтому в 3D видно,
    когда поза требует больше, чем может привод (призрак убегает от рамы).
    """
    name = "Симулятор"

    HOMING_SPEED = 0.25    # доля хода в секунду
    # «датчик» симулятора: какие показания АЦП у крайних положений
    SENSOR_MIN = (412, 398, 405, 401)
    SENSOR_MAX = (3690, 3702, 3688, 3695)

    def __init__(self, full_stroke_speed: float = 1.5, lag: float = 0.015, n: int = 4):
        self.speed = full_stroke_speed
        self.lag = lag
        self.n = n
        self._pos = [0.5] * n
        self._target = [0.5] * n
        self._state = pr.STATE_READY
        self._home_steps: list = []
        self._home_total = 1
        self.calibration = self._sensor_table()

    def _sensor_table(self):
        return [(lo, hi) for lo, hi in zip(self.SENSOR_MIN[:self.n], self.SENSOR_MAX[:self.n])]

    def set_targets(self, targets):
        if self._state in (pr.STATE_READY, pr.STATE_RUNNING):
            self._target = list(targets)[:self.n]
            self._state = pr.STATE_RUNNING

    def start_homing(self):
        # тот же порядок, что будет в прошивке: каждый привод вниз, вверх, в центр
        self.calibration = None
        self._home_steps = []
        for i in range(self.n):
            self._home_steps += [(i, 0.0), (i, 1.0), (i, 0.5)]
        self._home_total = len(self._home_steps)
        self._state = pr.STATE_HOMING

    def enable(self):
        if self._state in (pr.STATE_ESTOP, pr.STATE_IDLE):
            self._state = pr.STATE_READY

    def estop(self):
        self._state = pr.STATE_ESTOP
        self._target = list(self._pos)   # остановиться на месте
        self._home_steps = []

    def update(self, dt):
        if self._state == pr.STATE_ESTOP:
            return
        if self._state == pr.STATE_HOMING:
            i, goal = self._home_steps[0]
            step = self.HOMING_SPEED * dt
            d = goal - self._pos[i]
            self._pos[i] += max(-step, min(step, d))
            if abs(goal - self._pos[i]) < 1e-6:
                self._home_steps.pop(0)
                if not self._home_steps:
                    self.calibration = self._sensor_table()
                    self._target = [0.5] * self.n
                    self._state = pr.STATE_READY
            return
        k = min(1.0, dt / self.lag) if self.lag > 0 else 1.0
        max_step = self.speed * dt
        for i in range(self.n):
            d = (self._target[i] - self._pos[i]) * k
            self._pos[i] += max(-max_step, min(max_step, d))

    @property
    def positions(self):
        return list(self._pos)

    @property
    def state(self):
        return self._state

    @property
    def homing_progress(self):
        if self._state != pr.STATE_HOMING:
            return 100 if self.calibration else 0
        return int(100 * (self._home_total - len(self._home_steps)) / self._home_total)


class SerialPlatform(PlatformDevice):
    """ESP32 по USB-Serial. Требует pyserial и прошивку с протоколом из protocol.py.

    Отправка — из цикла движка (set_targets), приём статуса — в своём потоке.
    """
    name = "ESP32 (Serial)"

    def __init__(self, port: str, baud: int = 921600, serial_factory=None):
        self.port, self.baud = port, baud
        self._serial_factory = serial_factory
        self._ser = None
        self._seq = 0
        self._parser = pr.StatusParser()
        self._status: pr.Status | None = None
        self._last_status_t = 0.0
        self._rx_thread = None
        self._run = False
        self._lock = threading.Lock()

    def connect(self) -> bool:
        if self._serial_factory is not None:
            self._ser = self._serial_factory(self.port, self.baud)
        else:
            try:
                import serial  # pyserial
            except ImportError:
                raise RuntimeError("Не установлен pyserial: pip install pyserial")
            self._ser = serial.Serial(self.port, self.baud, timeout=0.02, write_timeout=0.02)
        self._run = True
        self._rx_thread = threading.Thread(target=self._rx_loop, name="SerialRx", daemon=True)
        self._rx_thread.start()
        self._send(pr.CMD_PING)
        return True

    def disconnect(self):
        self._run = False
        if self._ser:
            try:
                self._send(pr.CMD_DISABLE)
                self._ser.close()
            except Exception:
                pass
        self._ser = None

    def _send(self, cmd, targets=None):
        if not self._ser:
            return
        self._seq = (self._seq + 1) & 0xFF
        try:
            self._ser.write(pr.encode_command(self._seq, cmd, targets))
        except Exception:
            pass   # таймаут записи: следующий пакет уйдёт на следующем такте

    def _rx_loop(self):
        while self._run and self._ser:
            try:
                data = self._ser.read(64)
            except Exception:
                break
            if data:
                for st in self._parser.feed(data):
                    with self._lock:
                        self._status = st
                        self._last_status_t = time.perf_counter()

    def set_targets(self, targets):
        self._send(pr.CMD_SET_POS, targets)

    def start_homing(self):
        self._send(pr.CMD_HOME)

    def enable(self):
        self._send(pr.CMD_ENABLE)

    def estop(self):
        for _ in range(3):           # дублируем: команда критичная
            self._send(pr.CMD_ESTOP)

    @property
    def connected(self):
        return self._ser is not None and (time.perf_counter() - self._last_status_t) < 0.5

    @property
    def positions(self):
        with self._lock:
            return list(self._status.positions) if self._status else [0.5] * pr.N_SLOTS

    @property
    def state(self):
        with self._lock:
            return self._status.state if self._status else pr.STATE_IDLE

    @property
    def flags(self):
        with self._lock:
            return self._status.flags if self._status else 0

    @property
    def homing_progress(self):
        with self._lock:
            return self._status.homing_progress if self._status else 0
