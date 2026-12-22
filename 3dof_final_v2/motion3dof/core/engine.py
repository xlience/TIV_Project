"""Цикл движения: источник -> cueing -> кинематика -> (3D-модель + платформа).

Работает в отдельном потоке с фиксированной частотой (по умолчанию 250 Гц).
GUI никогда не трогает его напрямую: он меняет параметры через методы
с блокировкой и забирает готовый Snapshot по таймеру.

Вывод идёт ОДНОВРЕМЕННО в два места:
  * виртуальная платформа (SimulatedPlatform) — работает всегда, от неё
    рисуется 3D-модель, если реальной платформы нет или она не отвечает;
  * реальная платформа (ESP32 по Serial) — если подключена: ей уходят те же
    цели, а 3D-модель показывает её фактические положения по обратной связи.
Реальная платформа двигается только когда движение включено кнопкой.
"""
from __future__ import annotations

import math
import sys
import threading
import time
from dataclasses import dataclass, field

from . import kinematics as kin
from . import protocol as pr
from .config import AppConfig
from .cueing import MotionCueing, Pose
from .detector import GameDetector
from .device import PlatformDevice, SerialPlatform, SimulatedPlatform
from .fr_actuator import FrActuatorPlatform
from .filters import soft_limit
from .games import GameInfo
from .indirect import IndirectSource
from .inputs import InputState
from .memwatch import MemoryWatcher, WatchValues
from .telemetry import AcSharedMemorySource, SyntheticSource, TelemetryFrame

MODE_GAME = "game"
MODE_INDIRECT = "indirect"
MODE_SYNTH = "synthetic"
MODE_MANUAL = "manual"
MODE_SIGNAL = "signal"
MODES = {
    MODE_GAME: "Игра (автоопределение)",
    MODE_INDIRECT: "Игра без телеметрии (клавиши/руль/память)",
    MODE_SYNTH: "Синтетический круг",
    MODE_MANUAL: "Ручное управление",
    MODE_SIGNAL: "Генератор сигнала",
}


@dataclass
class SignalParams:
    axis: str = "pitch"          # pitch | roll | heave
    wave: str = "sine"           # sine | square | triangle
    amplitude: float = 0.5       # доля от предела оси
    freq: float = 0.5            # Гц


@dataclass
class Snapshot:
    t: float = 0.0
    mode: str = MODE_GAME
    game: GameInfo | None = None
    source_name: str = ""
    frame: TelemetryFrame | None = None
    target_pose: Pose = field(default_factory=Pose)
    actual_pose: Pose = field(default_factory=Pose)
    n: int = 4
    targets: list = field(default_factory=lambda: [0.5] * 4)
    positions: list = field(default_factory=lambda: [0.5] * 4)
    saturated: list = field(default_factory=lambda: [False] * 4)
    plane_error_mm: float = 0.0       # скручивание рамы при 4 приводах
    device_name: str = ""
    device_state: int = pr.STATE_IDLE
    device_flags: int = 0
    device_connected: bool = False
    hw_present: bool = False          # реальная платформа выбрана
    hw_connected: bool = False        # ... и отвечает
    homing_progress: int = 0
    device_message: str = ""          # последняя строка прошивки (для актуатора на NodeMCU)
    hw_slots: tuple = (0, 1, 2, 3)    # какие приводы реальные; остальные показаны по симуляции
    hw_estimated: bool = False        # положение реального привода рассчитано (нет обратной связи)
    calibration: list | None = None
    armed: bool = False
    loop_hz: float = 0.0
    error: str = ""
    input: InputState | None = None   # для игр без телеметрии
    memory: WatchValues | None = None


def _precise_timer(enable: bool):
    """На Windows поднимаем разрешение системного таймера до 1 мс."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        winmm = ctypes.WinDLL("winmm")
        (winmm.timeBeginPeriod if enable else winmm.timeEndPeriod)(1)
    except Exception:
        pass


class MotionEngine(threading.Thread):
    def __init__(self, cfg: AppConfig, memory=None):
        super().__init__(name="MotionEngine", daemon=True)
        self.cfg = cfg
        self.fs = float(cfg.loop_hz)
        self.dt = 1.0 / self.fs
        self._lock = threading.RLock()
        self._stop_evt = threading.Event()

        self.cueing = MotionCueing(cfg.cueing, self.fs)
        self.detector = GameDetector()
        self._sources: dict[str, object] = {}
        self._synthetic = SyntheticSource()
        self.mode = MODE_GAME
        self.manual_pose = Pose()
        self.signal = SignalParams()
        self._signal_t = 0.0
        self._error = ""
        self._last_game_key = None

        # память процесса игры для режима «без телеметрии» (создаётся по запросу GUI)
        self.memory = memory
        self._indirect: IndirectSource | None = None

        self.sim: SimulatedPlatform = SimulatedPlatform(n=cfg.geometry.n)
        self.hw: PlatformDevice | None = None
        self._apply_sim_speed()
        self.armed = True              # пока нет железа — только модель, ничего опасного
        self._hw_gain = 0.0
        self._snap = Snapshot()

    # ---------- управление из GUI ----------
    def set_mode(self, mode: str):
        with self._lock:
            if mode != self.mode:
                self.mode = mode
                self.cueing.reset()
                self._signal_t = 0.0

    def set_manual_pose(self, pose: Pose):
        with self._lock:
            self.manual_pose = pose

    def set_signal(self, sp: SignalParams):
        with self._lock:
            self.signal = sp

    def apply_config(self, cfg: AppConfig):
        with self._lock:
            self.cfg = cfg
            self.cueing.configure(cfg.cueing)
            if self.sim.n != cfg.geometry.n:
                self.sim = SimulatedPlatform(n=cfg.geometry.n)
            self._apply_sim_speed()
            if isinstance(self.hw, FrActuatorPlatform):
                self.hw.configure(bool(cfg.fr.invert), float(cfg.fr.gain), float(cfg.fr.deadband))
            self._drop_indirect()          # перечитать клавиши/адреса/модель

    def _apply_sim_speed(self):
        g = self.cfg.geometry
        full = 2 * kin.actuator_range_mm(g)
        self.sim.speed = g.max_speed / full if full > 0 else 1.0

    def set_armed(self, armed: bool):
        with self._lock:
            self.armed = armed
            if armed:
                self.sim.enable()
                if self.hw:
                    self.hw.enable()

    def estop(self):
        with self._lock:
            self.armed = False
            self._hw_gain = 0.0
            self.sim.estop()
            if self.hw:
                self.hw.estop()

    def start_homing(self):
        with self._lock:
            self.armed = False
            self._hw_gain = 0.0
            (self.hw or self.sim).start_homing()

    def use_device(self, kind: str, port: str = "", baud: int = 921600, serial_factory=None):
        """sim — только 3D-модель; serial — реальная платформа + 3D-модель.
        Бросает исключение при ошибке подключения (тогда ничего не меняется)."""
        with self._lock:
            old = self.hw
            if kind == "sim":
                self.hw = None
                self.armed = True
                self.sim.enable()
            else:
                if kind == "fr_actuator":
                    fr = self.cfg.fr
                    new = FrActuatorPlatform(port, baud or 115200, slot=int(fr.slot) - 1, invert=bool(fr.invert),
                                             gain=float(fr.gain), est_speed_mm_s=float(fr.est_speed),
                                             deadband_mm=float(fr.deadband),
                                             serial_factory=serial_factory)
                else:
                    new = SerialPlatform(port, baud, serial_factory=serial_factory)
                new.connect()
                self.hw = new
                self.armed = False        # реальное железо — только по явной кнопке
            self._hw_gain = 0.0
        if old:
            old.disconnect()

    # ---------- режим «без телеметрии» ----------
    def attach_memory(self, exe_name: str) -> bool:
        """Подключиться к процессу игры для чтения памяти (только чтение)."""
        with self._lock:
            if self.memory is None:
                from .memwatch import WinProcessMemory
                self.memory = WinProcessMemory()
            ok = self.memory.attach(exe_name)
            self._drop_indirect()
            return ok

    def _drop_indirect(self):
        self._indirect = None

    def _indirect_source(self) -> IndirectSource:
        if self._indirect is None:
            p = self.cfg.indirect
            watcher = MemoryWatcher(self.memory, self.cfg.watches) if self.memory else None
            self._indirect = IndirectSource(p, watcher=watcher)
        return self._indirect

    def snapshot(self) -> Snapshot:
        with self._lock:
            return self._snap

    def stop(self):
        self._stop_evt.set()

    # ---------- цикл ----------
    def run(self):
        _precise_timer(True)
        self.detector.start()
        next_t = time.perf_counter()
        hz_count, hz_t0, hz = 0, next_t, 0.0
        try:
            while not self._stop_evt.is_set():
                with self._lock:
                    try:
                        self._tick()
                        self._error = ""
                    except Exception as e:          # ошибка не должна ронять цикл
                        self._error = f"{type(e).__name__}: {e}"
                    self._snap.loop_hz = hz
                    self._snap.error = self._error
                hz_count += 1
                now = time.perf_counter()
                if now - hz_t0 >= 1.0:
                    hz, hz_count, hz_t0 = hz_count / (now - hz_t0), 0, now
                next_t += self.dt
                delay = next_t - time.perf_counter()
                if delay > 0:
                    time.sleep(delay)
                elif delay < -0.1:                  # сильно отстали (ПК подвис) — не догоняем
                    next_t = time.perf_counter()
        finally:
            self.detector.stop()
            self._drop_indirect()
            for src in self._sources.values():
                try:
                    src.close()
                except Exception:
                    pass
            if self.hw:
                self.hw.disconnect()
            _precise_timer(False)

    def _current_source(self):
        if self.mode == MODE_SYNTH:
            return None, self._synthetic
        if self.mode == MODE_INDIRECT:
            return None, self._indirect_source()
        game = self.detector.game
        if game is None:
            return None, None
        if game.key != self._last_game_key:        # сменилась игра — сбрасываем фильтры
            self._last_game_key = game.key
            self.cueing.reset()
        if game.kind == "indirect":
            return game, self._indirect_source()
        src = self._sources.get(game.key)
        if src is None:
            src = self._sources[game.key] = AcSharedMemorySource(game)
        return game, src

    def _signal_pose(self) -> Pose:
        sp, c = self.signal, self.cfg.cueing
        self._signal_t += self.dt
        ph = (self._signal_t * sp.freq) % 1.0
        if sp.wave == "square":
            v = 1.0 if ph < 0.5 else -1.0
        elif sp.wave == "triangle":
            v = 4 * ph - 1 if ph < 0.5 else 3 - 4 * ph
        else:
            v = math.sin(2 * math.pi * ph)
        lim = {"pitch": c.max_pitch, "roll": c.max_roll, "heave": c.max_heave}[sp.axis]
        val = v * sp.amplitude * lim
        return Pose(**{"pitch": 0.0, "roll": 0.0, "heave": 0.0, sp.axis: val})

    def _tick(self):
        cfg = self.cfg
        game, frame, src_name = None, None, ""

        if self.mode in (MODE_GAME, MODE_SYNTH, MODE_INDIRECT):
            game, src = self._current_source()
            if src is not None:
                src_name = src.name
                frame = src.read()
            pose = self.cueing.update(frame)
        elif self.mode == MODE_MANUAL:
            pose = self.manual_pose
            src_name = MODES[MODE_MANUAL]
        else:
            pose = self._signal_pose()
            src_name = MODES[MODE_SIGNAL]

        c = cfg.cueing
        pose = Pose(soft_limit(pose.pitch, c.max_pitch), soft_limit(pose.roll, c.max_roll),
                    soft_limit(pose.heave, c.max_heave))

        g = cfg.geometry
        acts = kin.inverse(pose, g)                 # цель «как задумано» — для 3D и симулятора
        targets = [a.normalized for a in acts]

        # --- виртуальная платформа: двигается всегда (кроме E-STOP)
        sim = self.sim
        if sim.state != pr.STATE_HOMING:
            sim.set_targets(targets)
        sim.update(self.dt)

        # --- реальная платформа: только при включённом движении, с плавным входом
        hw = self.hw
        if hw is not None:
            step = self.dt / max(c.fade_time, 1e-3)
            self._hw_gain = (min(1.0, self._hw_gain + step) if self.armed
                             else max(0.0, self._hw_gain - step))
            hw_acts = kin.inverse(pose.scaled(self._hw_gain), g)
            if hw.state != pr.STATE_HOMING:
                hw.set_targets([a.normalized for a in hw_acts])
            hw.update(self.dt)

        hw_live = hw is not None and hw.connected
        primary = hw if hw is not None else sim
        positions = list(sim.positions)
        real_slots = tuple(getattr(hw, "real_slots", range(pr.N_SLOTS))) if hw_live else ()
        if hw_live:
            hw_pos = hw.positions
            for i in real_slots:                 # реальные приводы — от платформы, остальные — симуляция
                positions[i] = hw_pos[i]
        positions = positions[:g.n]

        inp = mem = None
        src_obj = self._indirect if (game is not None and game.kind == "indirect") or \
            self.mode == MODE_INDIRECT else None
        if src_obj is not None:
            inp, mem = src_obj.last_input, src_obj.last_memory

        self._snap = Snapshot(
            t=time.perf_counter(), mode=self.mode, game=game, source_name=src_name,
            frame=frame, target_pose=pose, actual_pose=kin.forward(positions, g), n=g.n,
            targets=targets, positions=positions, saturated=[a.saturated for a in acts],
            plane_error_mm=kin.plane_error_mm(positions, g),
            device_name=(hw.name if hw is not None else "Только 3D-модель"),
            device_state=primary.state, device_flags=primary.flags,
            device_connected=hw_live if hw is not None else True,
            hw_present=hw is not None, hw_connected=hw_live,
            homing_progress=primary.homing_progress, calibration=primary.calibration,
            armed=self.armed, input=inp, memory=mem,
            device_message=getattr(hw, "last_message", "") if hw is not None else "",
            hw_slots=real_slots if hw_live else (), hw_estimated=isinstance(hw, FrActuatorPlatform),
        )
        return self._snap
