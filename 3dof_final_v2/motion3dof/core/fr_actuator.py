"""Правый передний актуатор: NodeMCU (ESP8266) + драйвер TB6600, текстовый протокол прошивки.

ПРОШИВКА НЕ МЕНЯЕТСЯ (firmware/nodemcu_fr_actuator/firmware_tb6600_esp8266.txt). Приложение подстраивается под неё.
Что принимает прошивка, 115200 бод, строки с '\\n':

    P:<мм>    цель в мм от нижнего края хода (0…30.20); прошивка сама зажимает до 4…765 шагов
    S:<шаги>  то же в шагах
    H         калибровка: вниз до концевика, отход на 30 шагов, затем в центр (блокирует прошивку на 1–2 с)
    C         в центр (384 шага ≈ 15.1 мм)
    IDLE      отпустить удержание (драйвер отключается), STOP — остановка и отключение драйвера
    ответы:   STATE:HOMING | STATE:READY | STATE:STOPPED | STATE:IDLE_NO_HOLD | WARN:... | ERR:...

Особенности прошивки, которые учтены:
  * при каждом открытии порта плата перезагружается и сама калибруется (≈2–3 с), затем присылает STATE:READY;
  * если 1,5 с не приходит P/S/C, прошивка уходит в центр — поэтому цель повторяется не реже 2,5 раз в секунду;
  * если цель не меняется 120 мс, прошивка отпускает удержание (DISABLE_HOLD_WHEN_IDLE) — это её настройка;
  * положение прошивка не сообщает: «фактическое» положение для 3D рассчитывается.

Устойчивость: запись в порт идёт в отдельном потоке (цикл движка не блокируется при зависании порта); команды
отправляются не чаще 50 раз в секунду и только при изменении цели не менее чем на 0,12 мм (3 шага) — мелкое
«дрожание» цели не превращается в дребезг шагов; нейтраль и крайние значения отправляются точно. Нейтраль и крайние
точки заданы прошивкой и здесь только повторены константами.
"""
from __future__ import annotations

import collections
import math
import threading
import time

from . import protocol as pr
from .device import PlatformDevice

# --- константы из прошивки (НЕ менять без изменения прошивки) -----------------
MM_PER_STEP = math.pi * 40.0 / (200 * 16)        # шестерня 40 мм, 200 шагов/об, микрошаг 1/16 = 0.03927 мм
SPAN_STEPS = 769                                  # TRAVEL_STEPS
SPAN_MM = 30.20                                   # TRAVEL_MM
NEUTRAL_STEPS = SPAN_STEPS // 2                   # CENTER_STEPS = 384 шага (то, куда идёт команда C)
NEUTRAL_MM = NEUTRAL_STEPS * MM_PER_STEP          # 15.08 мм; P:15.08 даёт ровно 384 шага, как C
FW_MARGIN_STEPS = 4                               # SAFE_MARGIN_STEPS: прошивка зажимает цель в 4…765 шагов
LIMIT_MIN_MM = 0.40                               # наш запас: 10 шагов от нижнего края (шире защиты прошивки)
LIMIT_MAX_MM = SPAN_MM - 0.40                     # 759 шагов от нижнего края
CMD_TIMEOUT_S = 1.5                               # TELEMETRY_TIMEOUT_MS: после этого прошивка уходит в центр
FW_MAX_SPEED_MM_S = 81.8                          # 1 / 480 мкс * MM_PER_STEP — самая быстрая скорость прошивки


def firmware_steps(mm: float) -> int:
    """Как прошивка переводит команду P:<мм> в шаги и зажимает цель (4…765 шагов)."""
    mm = max(0.0, min(SPAN_MM, mm))
    requested = int(mm / MM_PER_STEP + 0.5)
    return max(FW_MARGIN_STEPS, min(SPAN_STEPS - FW_MARGIN_STEPS, requested))


def target_mm(normalized: float, invert: bool = False, gain: float = 1.0) -> float:
    """Нормированное положение привода из модели (0…1, 0.5 — нейтраль) -> мм для команды P.

    Тот же ход в долях, что и в 3D-модели: 0.5 -> ровно нейтраль (384 шага) при любых invert/gain,
    привод вверх в модели -> больше мм (вверх). invert меняет направление, gain масштабирует отклонение;
    результат ограничен рабочим диапазоном (0.40…29.80 мм), который уже внутри защиты прошивки."""
    d = (normalized - 0.5) * SPAN_MM * gain
    if invert:
        d = -d
    return max(LIMIT_MIN_MM, min(LIMIT_MAX_MM, NEUTRAL_MM + d))


def normalized_from_mm(mm: float, invert: bool = False, gain: float = 1.0) -> float:
    """Обратное преобразование (для показа положения в 3D-модели)."""
    d = (mm - NEUTRAL_MM) / (SPAN_MM * max(gain, 1e-6))
    if invert:
        d = -d
    return max(0.0, min(1.0, 0.5 + d))


_EDGES = (NEUTRAL_MM, LIMIT_MIN_MM, LIMIT_MAX_MM)


class FrActuatorPlatform(PlatformDevice):
    """Один реальный привод (по умолчанию №2 = правый передний). Остальные три остаются симуляцией."""
    name = "NodeMCU + TB6600: правый передний актуатор"

    def __init__(self, port: str, baud: int = 115200, slot: int = 1, invert: bool = False, gain: float = 1.0,
                 est_speed_mm_s: float = FW_MAX_SPEED_MM_S, send_hz: float = 50.0, keepalive_s: float = 0.4,
                 deadband_mm: float = 0.12, assume_ready_after_s: float = 6.0, threaded: bool = True,
                 serial_factory=None, clock=time.perf_counter):
        self.port, self.baud = port, baud
        self.slot = slot
        self.real_slots = (slot,)
        self.invert, self.gain = invert, gain
        self.est_speed = est_speed_mm_s
        self.deadband = deadband_mm
        self._min_period = 1.0 / send_hz
        self._keepalive = keepalive_s
        self._assume_ready_after = assume_ready_after_s
        self._threaded = threaded
        self._factory = serial_factory
        self._clock = clock
        self._ser = None
        self._lock = threading.Lock()
        self._run = False
        self._state = pr.STATE_IDLE
        self._flags = 0
        self._flag_t = 0.0
        self._progress = 0
        self._est_mm = NEUTRAL_MM
        self._target_mm = NEUTRAL_MM
        self._last_sent_mm: float | None = None
        self._last_send_t = 0.0
        self._connect_t = 0.0
        self._got_state = False
        self._write_ok = True
        self.messages: collections.deque[str] = collections.deque(maxlen=30)
        self.sent_commands: list[str] = []          # последние команды (диагностика и тесты)

    # ------------------------------------------------------------ подключение
    def configure(self, invert: bool, gain: float, deadband_mm: float | None = None) -> None:
        self.invert, self.gain = invert, gain
        if deadband_mm is not None:
            self.deadband = deadband_mm

    def connect(self) -> bool:
        if self._factory is not None:
            self._ser = self._factory(self.port, self.baud)
        else:
            try:
                import serial  # pyserial
            except ImportError:
                raise RuntimeError("Не установлен pyserial: pip install pyserial")
            try:
                self._ser = serial.Serial(self.port, self.baud, timeout=0.05, write_timeout=0.2)
            except Exception as e:
                raise RuntimeError(f"Не удалось открыть {self.port}: {e}. Закройте монитор порта и старый скрипт "
                                   f"(порт открывает только одна программа).")
        for line in ("dtr", "rts"):                      # как в рабочем скрипте: линии сброса в неактивном состоянии
            try:
                setattr(self._ser, line, False)
            except Exception:
                pass
        self._connect_t = self._clock()
        self._write_ok = True
        self._run = True
        self._rx = threading.Thread(target=self._rx_loop, name="FrActuatorRx", daemon=True)
        self._rx.start()
        if self._threaded:
            self._tx = threading.Thread(target=self._tx_loop, name="FrActuatorTx", daemon=True)
            self._tx.start()
        self._log("порт открыт; ожидание STATE:READY (плата перезагружается и сама калибруется)")
        return True

    def disconnect(self) -> None:
        self._run = False
        ser, self._ser = self._ser, None
        if ser is not None:
            try:
                if self._state not in (pr.STATE_ESTOP, pr.STATE_FAULT):
                    self._write(ser, "C")                    # уходим в центр
                ser.close()
            except Exception:
                pass

    # ------------------------------------------------------------ приём
    def _log(self, text: str) -> None:
        self.messages.append(text)

    def _lost(self, why: str) -> None:
        with self._lock:
            if self._write_ok:
                self._write_ok = False
                self._state = pr.STATE_FAULT
        self._log(f"ERR:СВЯЗЬ ({why}) — нажмите «Подключить»")

    def _rx_loop(self) -> None:
        buf = b""
        while self._run and self._ser is not None:
            try:
                data = self._ser.read(64)
            except Exception as e:
                self._lost(type(e).__name__)
                break
            if not data:
                continue
            buf += data
            if len(buf) > 512:                            # мусор без перевода строки (скорость загрузчика платы)
                buf = buf[-128:]
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                self._on_line(line.decode("utf-8", errors="ignore").strip())

    def _on_line(self, line: str) -> None:
        if not line.startswith(("STATE:", "WARN:", "ERR:")):
            return                                        # загрузочный мусор платы и посторонние строки
        self._log(line)
        with self._lock:
            if line.startswith("STATE:HOMING"):
                self._state, self._progress, self._got_state = pr.STATE_HOMING, 50, True
                self._last_sent_mm = None
            elif line.startswith("STATE:READY"):
                self._state, self._progress, self._got_state = pr.STATE_READY, 100, True
                self._est_mm = self._target_mm = NEUTRAL_MM        # после калибровки прошивка ставит центр
                self._last_sent_mm = None
            elif line.startswith("STATE:STOPPED"):
                self._state = pr.STATE_ESTOP
            elif line.startswith(("WARN:TOP_LIMIT", "WARN:BOT_LIMIT")):
                self._flags |= pr.FLAG_LIMIT
                self._flag_t = self._clock()
            elif line.startswith("ERR:") and not line.startswith("ERR:СВЯЗЬ"):
                self._state = pr.STATE_FAULT

    # ------------------------------------------------------------ отправка
    def _write(self, ser, text: str) -> None:
        try:
            ser.write((text + "\n").encode("ascii"))
            self.sent_commands.append(text)
            del self.sent_commands[:-200]
        except Exception as e:
            self._lost(type(e).__name__)

    def _send(self, text: str) -> None:
        ser = self._ser
        if ser is not None and self._write_ok:
            self._write(ser, text)

    def _tx_loop(self) -> None:
        while self._run:
            try:
                self._pump(self._clock())
            except Exception:
                pass
            time.sleep(0.01)

    def _pump(self, now: float) -> None:
        """Решает, нужно ли сейчас отправить цель (редкая отправка, мёртвая зона, keep-alive)."""
        with self._lock:
            if self._state not in (pr.STATE_READY, pr.STATE_RUNNING) or not self._write_ok:
                return
            target, last = self._target_mm, self._last_sent_mm
            period = now - self._last_send_t
            delta = None if last is None else abs(target - last)
            edge = any(abs(target - e) < 1e-6 for e in _EDGES)
            changed = last is None or delta >= self.deadband or (edge and delta >= 0.005)
            if changed and period >= self._min_period:
                send_mm = target
            elif period >= self._keepalive:
                send_mm = last if last is not None else target
            else:
                return
            self._last_sent_mm = send_mm
            self._last_send_t = now
            self._state = pr.STATE_RUNNING if abs(send_mm - NEUTRAL_MM) > 0.05 else pr.STATE_READY
        self._send(f"P:{send_mm:.2f}")

    # ------------------------------------------------------------ интерфейс устройства
    def set_targets(self, targets: list[float]) -> None:
        n = targets[self.slot] if len(targets) > self.slot else 0.5
        self._target_mm = target_mm(n, self.invert, self.gain)

    def update(self, dt: float) -> None:
        now = self._clock()
        with self._lock:
            if (self._state == pr.STATE_IDLE and not self._got_state and self._write_ok
                    and now - self._connect_t > self._assume_ready_after):
                # плата не перезагрузилась при открытии порта и ничего не прислала: считаем её готовой
                self._state = pr.STATE_READY
                self._log("STATE от прошивки не получен: считаю, что она уже откалибрована (при необходимости — «Автокалибровка»)")
            if self._flags and now - self._flag_t > 2.0:
                self._flags = 0
            movable = self._state in (pr.STATE_READY, pr.STATE_RUNNING)
        if movable:
            step = self.est_speed * dt
            self._est_mm += max(-step, min(step, self._target_mm - self._est_mm))
        if not self._threaded:
            self._pump(now)

    def start_homing(self) -> None:
        with self._lock:
            self._state, self._progress = pr.STATE_HOMING, 10
            self._last_sent_mm = None
        self._send("H")

    def enable(self) -> None:
        with self._lock:
            if self._state in (pr.STATE_ESTOP, pr.STATE_IDLE):
                self._state = pr.STATE_READY
            self._last_sent_mm = None
        self._send("C")

    def estop(self) -> None:
        with self._lock:
            self._state = pr.STATE_ESTOP
        for _ in range(2):
            self._send("STOP")                              # драйвер отключается, мотор свободен

    # ------------------------------------------------------------ состояние
    @property
    def connected(self) -> bool:
        return self._ser is not None and self._write_ok and self._run

    @property
    def positions(self) -> list[float]:
        out = [0.5] * pr.N_SLOTS
        out[self.slot] = normalized_from_mm(self._est_mm, self.invert, self.gain)
        return out

    @property
    def state(self) -> int:
        with self._lock:
            return self._state

    @property
    def flags(self) -> int:
        with self._lock:
            return self._flags

    @property
    def homing_progress(self) -> int:
        with self._lock:
            return self._progress

    @property
    def last_message(self) -> str:
        return self.messages[-1] if self.messages else ""
