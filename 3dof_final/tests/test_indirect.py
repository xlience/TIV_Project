"""Тесты единых осей, игр без телеметрии, памяти и одновременного вывода (платформа + 3D)."""
import ctypes
import struct
import time

import numpy as np
import pytest

from motion3dof.core import ac_structs as acs
from motion3dof.core import protocol as pr
from motion3dof.core.config import AppConfig, CueingParams, IndirectParams
from motion3dof.core.cueing import MotionCueing
from motion3dof.core.engine import MODE_INDIRECT, MODE_SIGNAL, MotionEngine, SignalParams
from motion3dof.core.games import GAMES_BY_KEY
from motion3dof.core.indirect import IndirectSource, VehicleEstimator
from motion3dof.core.inputs import InputBackend, InputSampler, vk_code
from motion3dof.core.memwatch import MemoryBackend, MemoryWatcher, Region, Scanner, ScanTooBroad
from motion3dof.core.telemetry import STATUS_LIVE, AcSharedMemorySource

G = 9.80665


# ------------------------------------------------------------------ вспомогательное
class FakeView:
    """Подставной блок shared memory (интерфейс SharedMemoryView)."""
    is_open = True

    def __init__(self, data: bytearray):
        self.buf = data

    def open(self):
        return True

    def read_into(self, st):
        ctypes.memmove(ctypes.addressof(st), bytes(self.buf[:ctypes.sizeof(st)]), ctypes.sizeof(st))

    def read_into_at(self, st, offset):
        ctypes.memmove(ctypes.addressof(st), bytes(self.buf[offset:offset + ctypes.sizeof(st)]),
                       ctypes.sizeof(st))

    def read_int32(self, off=0):
        return int.from_bytes(self.buf[off:off + 4], "little", signed=True)

    def close(self):
        pass


# ------------------------------------------------------------------ единые оси AC
def test_ac_right_turn_and_braking_are_unified():
    p = acs.PhysicsPrefix()
    p.packetId, p.accG[0], p.accG[1], p.accG[2] = 5, -1.1, 0.05, -0.9   # сырой правый поворот и торможение
    g = acs.GraphicsPrefix()
    g.status = acs.AC_STATUS_LIVE
    src = AcSharedMemorySource(GAMES_BY_KEY["ac"])
    src._phys, src._graph = FakeView(bytearray(p)), FakeView(bytearray(g))
    f = src.read()
    assert f.acc_lat == pytest.approx(1.1, abs=1e-6) and f.acc_long == pytest.approx(-0.9, abs=1e-6)
    assert f.status == STATUS_LIVE


# ------------------------------------------------------------------ ввод
class FakeBackend(InputBackend):
    def __init__(self):
        self.keys, self.fg, self.axes, self.pad = set(), "speed2.exe", None, None

    def key_down(self, vk):
        return vk in self.keys

    def joystick(self, dev_id):
        return self.axes

    def gamepad(self, dev_id=0):
        return self.pad

    def foreground_exe(self):
        return self.fg


def hold(sampler, seconds, dt=0.004):
    st = None
    for _ in range(int(seconds / dt)):
        st = sampler.read(dt)
    return st


def test_vk_codes():
    assert vk_code("up") == 0x26 and vk_code("N") == ord("N") and vk_code("space") == 0x20
    assert vk_code("F5") == 0x74 and vk_code("num4") == 0x64 and vk_code("???") is None


def test_keyboard_steer_ramps_and_centers():
    be, p = FakeBackend(), IndirectParams()
    s = InputSampler(p, be)
    be.keys = {vk_code("RIGHT"), vk_code("UP")}
    st = hold(s, 0.1)
    assert 0.2 < st.steer < 0.4 and 0.2 < st.throttle < 0.5          # плавно, не скачком
    st = hold(s, 1.0)
    assert st.steer == pytest.approx(1.0) and st.throttle == pytest.approx(1.0)
    be.keys = set()
    assert hold(s, 1.0).steer == pytest.approx(0.0, abs=1e-6)


def test_ignores_keys_when_game_not_focused():
    be, p = FakeBackend(), IndirectParams()
    be.keys = {vk_code("LEFT"), vk_code("UP"), vk_code("N")}
    be.fg = "chrome.exe"
    st = hold(InputSampler(p, be), 1.0)
    assert not st.focused and st.steer == 0 and st.throttle == 0 and not st.nitro


def test_wheel_and_gamepad():
    be = FakeBackend()
    p = IndirectParams(input_device="wheel", steer_axis=0, throttle_axis=1, brake_axis=2, invert_steer=True)
    be.axes = [0.5, 1.0, -1.0, 0, 0, 0]
    st = InputSampler(p, be).read(0.01)
    assert st.device == "wheel" and st.steer < -0.4 and st.throttle == pytest.approx(1.0)
    assert st.brake == pytest.approx(0.0)
    be.axes = None                                                 # руль отключили -> клавиатура
    assert InputSampler(p, be).read(0.01).device == "keyboard"
    be.pad = (0.4, 0.7, 0.1)
    st = InputSampler(IndirectParams(input_device="gamepad"), be).read(0.01)
    assert st.device == "gamepad" and st.steer > 0.3 and st.throttle == pytest.approx(0.7)


# ------------------------------------------------------------------ модель и источник
def test_estimator_accelerates_brakes_and_steers():
    from motion3dof.core.inputs import InputState
    est, p = VehicleEstimator(IndirectParams()), IndirectParams()
    first = est.update(InputState(throttle=1.0), 0.004)
    assert first[0] > 0.3
    for _ in range(2500):
        out = est.update(InputState(throttle=1.0), 0.004)
    assert 80 < out[3] <= p.max_speed_kmh * 1.3
    speed_before = out[3]
    for _ in range(250):
        out = est.update(InputState(brake=1.0), 0.004)
    assert out[0] < -0.5 and out[3] < speed_before
    assert est.update(InputState(steer=1.0), 0.004)[1] > 0          # руль вправо -> + (правый поворот)
    assert est.update(InputState(steer=-1.0), 0.004)[1] < 0


def test_estimator_nitro_and_measured_speed():
    from motion3dof.core.inputs import InputState
    est = VehicleEstimator(IndirectParams())
    verts, longs = [], []
    for _ in range(500):
        out = est.update(InputState(throttle=1.0), 0.004, nitro_on=True)
        verts.append(out[2]); longs.append(out[0])
    assert max(abs(v) for v in verts) > 0.1                          # тряска
    base = VehicleEstimator(IndirectParams())
    nitro_long = longs[-1]
    plain_long = [base.update(InputState(throttle=1.0), 0.004)[0] for _ in range(500)][-1]
    assert nitro_long > plain_long                                   # добавка ускорения
    # скорость из памяти: +10 км/ч за секунду ≈ 0.283 g
    est = VehicleEstimator(IndirectParams())
    res = None
    for i in range(251):
        res = est.update(InputState(), 0.004, measured_kmh=50 + 10 * i * 0.004)
    assert res[0] == pytest.approx(10 / 3.6 / G, abs=0.03) and res[3] == pytest.approx(60.0, abs=0.1)


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += 0.004
        return self.t


def test_indirect_source_drives_cueing_directions():
    be, p = FakeBackend(), IndirectParams()
    src = IndirectSource(p, InputSampler(p, be), clock=FakeClock())
    c = MotionCueing(CueingParams(), 250)
    be.keys = {vk_code("UP")}
    for _ in range(1500):                                            # разгон до скорости
        src.read()
    be.keys = {vk_code("UP"), vk_code("RIGHT")}
    rolls = [c.update(src.read()).roll for _ in range(750)]
    assert min(rolls) < -2.0                                         # правый поворот: левый борт вниз
    be.keys = {vk_code("DOWN")}
    pitches = [c.update(src.read()).pitch for _ in range(500)]
    assert min(pitches) < -2.0                                       # торможение: нос вниз
    f = src.read()
    assert f.inferred and f.status == STATUS_LIVE
    be.fg = "explorer.exe"
    assert src.read().status != STATUS_LIVE                          # окно игры не активно -> пауза


# ------------------------------------------------------------------ память
class FakeMemory(MemoryBackend):
    def __init__(self, base=0x400000, size=0x20000):
        self.base, self.data = base, bytearray(size)

    def regions(self):
        return [Region(self.base, len(self.data))]

    def read(self, address, size):
        off = address - self.base
        if off < 0 or off >= len(self.data):
            return None
        return bytes(self.data[off:off + size])

    def put_float(self, address, v):
        struct.pack_into("<f", self.data, address - self.base, v)

    def put_int(self, address, v):
        struct.pack_into("<i", self.data, address - self.base, v)


def test_scanner_finds_speed_by_changes():
    mem, rng = FakeMemory(), np.random.default_rng(1)
    noise = rng.uniform(1, 500, 0x20000 // 4).astype("<f4")
    mem.data[:] = noise.tobytes()
    speed, decoy, static = 0x400100, 0x400200, 0x400300
    mem.put_float(speed, 87.0); mem.put_float(decoy, 87.0); mem.put_float(static, 87.0)

    sc = Scanner(mem, "float32")
    assert sc.first_scan(exact=87.0, tol=0.5) >= 3
    mem.put_float(speed, 120.0); mem.put_float(decoy, 3.0)          # разогнались; «двойник» упал
    n = sc.next_scan("increased")
    assert 0x400100 in [a for a, _ in sc.top(50)] and n < 10
    mem.put_float(speed, 120.0)
    sc.next_scan("unchanged")
    sc.next_scan("exact", 120.0, 0.5)
    assert [a for a, _ in sc.top(10)] == [speed]


def test_scanner_unknown_value_and_limit():
    mem = FakeMemory()
    mem.data[:] = np.linspace(1, 100, 0x20000 // 4).astype("<f4").tobytes()
    sc = Scanner(mem, "float32")
    assert sc.first_scan(None) > 1000
    sc2 = Scanner(mem, "float32", max_candidates=100)
    with pytest.raises(ScanTooBroad):
        sc2.first_scan(None)
    si = Scanner(mem, "int32")
    mem.put_int(0x400400, 123456)
    assert 0x400400 in [a for a, _ in (si.first_scan(exact=123456, tol=0) and si.top(5))]


def test_watcher_roles_and_scale():
    mem = FakeMemory()
    mem.put_float(0x400100, 60.0); mem.put_int(0x400200, 1)
    w = MemoryWatcher(mem, [
        {"label": "скорость", "address": "0x400100", "type": "float32", "role": "speed_kmh", "scale": 1.609},
        {"label": "нитро", "address": "400200", "type": "int32", "role": "nitro"},
        {"label": "плохой", "address": "zzz", "type": "float32", "role": "other"}])
    v = w.read()
    assert v.speed_kmh == pytest.approx(96.54, abs=0.01) and v.nitro is True
    assert len(w.entries) == 2


def test_indirect_uses_memory_speed():
    mem = FakeMemory()
    mem.put_float(0x400100, 100.0)
    p = IndirectParams()
    watcher = MemoryWatcher(mem, [{"label": "v", "address": "0x400100", "type": "float32", "role": "speed_kmh"}])
    src = IndirectSource(p, InputSampler(p, FakeBackend()), watcher=watcher, clock=FakeClock())
    f = src.read()
    assert f.speed_kmh == pytest.approx(100.0, abs=0.1)
    mem.put_int(0x400200, 0)


# ------------------------------------------------------------------ платформа + 3D одновременно
class FakeSerial:
    """Эмулятор прошивки на уровне байтов: отвечает статусом, повторяя цели как положения."""

    def __init__(self):
        self.rx, self.written, self.respond = bytearray(), bytearray(), True
        self.pos, self.state, self.cmds = [0.5] * 4, pr.STATE_READY, []

    def write(self, data):
        self.written += data
        body = data[2:-1]
        seq, cmd, *p = struct.unpack("<BBHHHH", body)
        self.cmds.append(cmd)
        if cmd == pr.CMD_SET_POS and self.state != pr.STATE_ESTOP:
            self.pos, self.state = [v / 65535 for v in p], pr.STATE_RUNNING
        elif cmd == pr.CMD_ESTOP:
            self.state = pr.STATE_ESTOP
        elif cmd == pr.CMD_ENABLE and self.state == pr.STATE_ESTOP:
            self.state = pr.STATE_READY
        if self.respond:
            self.rx += pr.encode_status(pr.Status(seq, self.state, tuple(self.pos), 0, 100))

    def read(self, n):
        time.sleep(0.004)
        out = bytes(self.rx[:n])
        del self.rx[:n]
        return out

    def close(self):
        pass


def _wait(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_platform_and_model_move_together_and_fallback():
    fake = FakeSerial()
    eng = MotionEngine(AppConfig())
    eng.start()
    try:
        eng.set_signal(SignalParams(axis="pitch", amplitude=1.0, freq=0.7)); eng.set_mode(MODE_SIGNAL)
        # 1) платформы нет: двигается только 3D-модель
        assert _wait(lambda: abs(eng.snapshot().actual_pose.pitch) > 1.0)
        s = eng.snapshot()
        assert not s.hw_present and s.n == 4 and len(s.positions) == 4

        # 2) платформа подключена, но движение не включено: модель показывает факт (нейтраль), цель живёт
        eng.use_device("serial", "COM_TEST", serial_factory=lambda port, baud: fake)
        assert _wait(lambda: eng.snapshot().hw_connected)
        time.sleep(0.5)
        s = eng.snapshot()
        assert s.hw_present and not s.armed
        assert max(abs(p - 0.5) for p in s.positions) < 0.02
        assert abs(s.target_pose.pitch) > 0.5 or abs(eng.sim.positions[0] - 0.5) > 0.0

        # 3) включили движение: цели уходят в платформу, 3D показывает её обратную связь
        eng.set_armed(True)
        assert _wait(lambda: max(abs(p - 0.5) for p in eng.snapshot().positions) > 0.05, 4.0)
        s = eng.snapshot()
        assert pr.CMD_SET_POS in fake.cmds and s.hw_connected
        assert s.positions[0] == pytest.approx(fake.pos[0], abs=0.08)

        # 4) связь пропала: 3D-модель продолжает двигаться по симуляции
        fake.respond = False
        assert _wait(lambda: not eng.snapshot().hw_connected, 3.0)
        a = eng.snapshot().actual_pose.pitch
        assert _wait(lambda: abs(eng.snapshot().actual_pose.pitch - a) > 0.3, 3.0)

        # 5) E-STOP доходит до платформы
        fake.respond = True
        eng.estop()
        assert _wait(lambda: pr.CMD_ESTOP in fake.cmds) and not eng.armed
    finally:
        eng.stop(); eng.join(2)


def test_engine_indirect_mode_end_to_end():
    be = FakeBackend()
    cfg = AppConfig()
    eng = MotionEngine(cfg)
    eng._indirect = IndirectSource(cfg.indirect, InputSampler(cfg.indirect, be))
    eng.start()
    try:
        eng.set_mode(MODE_INDIRECT)
        be.keys = {vk_code("UP")}
        time.sleep(1.5)
        be.keys = {vk_code("UP"), vk_code("RIGHT")}
        assert _wait(lambda: eng.snapshot().target_pose.roll < -0.8, 4.0)
        s = eng.snapshot()
        assert s.frame is not None and s.frame.inferred and s.input is not None and s.input.steer > 0.3
        assert s.source_name.startswith("Игра без телеметрии")
    finally:
        eng.stop(); eng.join(2)
