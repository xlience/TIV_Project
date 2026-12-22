"""Актуатор NodeMCU + TB6600 (прошивка firmware_tb6600_esp8266): совместимость, соответствие 3D-модели, устойчивость."""
import math
import re
import time
from pathlib import Path

import pytest

from motion3dof.core import fr_actuator as fr
from motion3dof.core import kinematics as kin
from motion3dof.core import protocol as pr
from motion3dof.core.config import AppConfig, Geometry, load_config, save_config
from motion3dof.core.cueing import Pose
from motion3dof.core.engine import MODE_MANUAL, MODE_SYNTH, MotionEngine

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware" / "nodemcu_fr_actuator" / "firmware_tb6600_esp8266.txt"
GRAMMAR = re.compile(r"^(P:\d+\.\d{2}|S:\d+|H|C|IDLE|STOP)$")     # строки, которые понимает прошивка


# ------------------------------------------------------------------ совместимость с прошивкой
def _fw_const(name: str) -> float:
    text = FIRMWARE.read_text(encoding="utf-8", errors="ignore")
    m = re.search(rf"{name}\s*=\s*([0-9.]+)", text)
    assert m, name
    return float(m.group(1))


def test_constants_match_firmware_source():
    gear = _fw_const("GEAR_DIAMETER_MM")
    text = FIRMWARE.read_text(encoding="utf-8", errors="ignore")
    assert re.search(r"STEPS_PER_REV\s*=\s*200\s*\*\s*16", text)               # 3200 шагов на оборот
    mm_per_step = math.pi * gear / 3200
    travel_steps, margin = _fw_const("TRAVEL_STEPS"), _fw_const("SAFE_MARGIN_STEPS")
    assert fr.MM_PER_STEP == pytest.approx(mm_per_step, rel=1e-9)
    assert fr.SPAN_STEPS == int(travel_steps) and fr.SPAN_MM == pytest.approx(travel_steps * mm_per_step, abs=0.01)
    assert fr.NEUTRAL_STEPS == int(travel_steps) // 2 == 384                    # CENTER_STEPS прошивки
    assert fr.NEUTRAL_MM == pytest.approx(384 * mm_per_step, rel=1e-12)
    assert fr.FW_MARGIN_STEPS == int(margin)
    assert fr.CMD_TIMEOUT_S == pytest.approx(_fw_const("TELEMETRY_TIMEOUT_MS") / 1000)
    assert fr.FW_MAX_SPEED_MM_S == pytest.approx(1e6 / _fw_const("RUN_MIN_DELAY_US") * mm_per_step, abs=0.2)
    # наши границы лежат внутри защиты прошивки (4…765 шагов) и не заходят в неё
    assert fr.firmware_steps(float(f"{fr.LIMIT_MIN_MM:.2f}")) == 10 > fr.FW_MARGIN_STEPS
    assert fr.firmware_steps(float(f"{fr.LIMIT_MAX_MM:.2f}")) == 759 < fr.SPAN_STEPS - fr.FW_MARGIN_STEPS


def test_firmware_text_is_the_delivered_one():
    text = FIRMWARE.read_text(encoding="utf-8", errors="ignore")
    for needle in ("TB6600", "P:", "STATE:READY", "TELEMETRY_TIMEOUT_MS", "IDLE_RELEASE_MS", '"STOP"'):
        assert needle in text or needle.strip('"') in text, needle


# ------------------------------------------------------------------ отображение модель -> мм
def test_neutral_is_untouched():
    for invert in (False, True):
        for gain in (0.5, 1.0, 2.0):
            mm = fr.target_mm(0.5, invert, gain)
            assert mm == pytest.approx(fr.NEUTRAL_MM, abs=1e-9)
            assert fr.firmware_steps(float(f"{mm:.2f}")) == 384          # ровно та точка, куда идёт команда C


def test_edges_stay_inside_firmware_limits():
    for i in range(0, 101):
        for gain in (1.0, 4.0):
            assert 10 <= fr.firmware_steps(float(f"{fr.target_mm(i / 100, gain=gain):.2f}")) <= 759


def test_limits_never_exceeded_and_monotonic():
    last = -1.0
    for i in range(0, 101):
        mm = fr.target_mm(i / 100)
        assert fr.LIMIT_MIN_MM <= mm <= fr.LIMIT_MAX_MM
        assert mm >= last
        last = mm
    assert fr.target_mm(0.0) == fr.LIMIT_MIN_MM and fr.target_mm(1.0) == fr.LIMIT_MAX_MM
    assert fr.target_mm(5.0, gain=4.0) == fr.LIMIT_MAX_MM and fr.target_mm(-5.0) == fr.LIMIT_MIN_MM


def test_invert_mirrors_around_neutral():
    for n in (0.1, 0.3, 0.45, 0.7, 0.9):
        up, down = fr.target_mm(n) - fr.NEUTRAL_MM, fr.target_mm(n, invert=True) - fr.NEUTRAL_MM
        assert up == pytest.approx(-down, abs=1e-9)


def test_roundtrip_with_estimate():
    for n in (0.2, 0.5, 0.8):
        assert fr.normalized_from_mm(fr.target_mm(n, True, 1.5), True, 1.5) == pytest.approx(n, abs=1e-9)


def _fr_mm(pose: Pose) -> float:
    return fr.target_mm(kin.inverse(pose, Geometry())[1].normalized)      # привод 2 = правый передний


def test_direction_matches_3d_model():
    """Правый передний привод в модели: выше нейтрали -> больше мм; ниже -> меньше мм."""
    n = fr.NEUTRAL_MM
    assert _fr_mm(Pose()) == pytest.approx(n)
    assert _fr_mm(Pose(pitch=+3)) > n and _fr_mm(Pose(pitch=-3)) < n
    assert _fr_mm(Pose(roll=-4)) > n and _fr_mm(Pose(roll=+4)) < n
    assert _fr_mm(Pose(heave=+15)) > n and _fr_mm(Pose(heave=-15)) < n
    a = kin.inverse(Pose(pitch=3), Geometry())[1]
    assert (_fr_mm(Pose(pitch=3)) - n) / fr.SPAN_MM == pytest.approx(a.normalized - 0.5, abs=1e-9)


# ------------------------------------------------------------------ поведение устройства
class FakeSerial:
    def __init__(self, *_):
        self.rx, self.tx = bytearray(), []
        self.closed = False
        self.dtr, self.rts = True, True
        self.write_delay = 0.0
        self.fail_write = False
        self.fail_read = False

    def feed(self, text):
        self.rx += text if isinstance(text, bytes) else text.encode()

    def write(self, data):
        if self.write_delay:
            time.sleep(self.write_delay)
        if self.fail_write:
            raise OSError("порт недоступен")
        self.tx.append(data.decode().strip())

    def read(self, n):
        time.sleep(0.003)
        if self.fail_read:
            raise OSError("устройство отключено")
        out = bytes(self.rx[:n]); del self.rx[:n]
        return out

    def close(self):
        self.closed = True


class Clock:
    def __init__(self): self.t = 100.0
    def __call__(self): return self.t


def make(threaded=False, **kw):
    ser, clock = FakeSerial(), Clock()
    dev = fr.FrActuatorPlatform("COM9", 115200, serial_factory=lambda p, b: ser, clock=(clock if not threaded else time.perf_counter),
                                threaded=threaded, **kw)
    dev.connect()
    return dev, ser, clock


def wait(cond, t=1.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False


def ready(dev, ser):
    ser.feed("STATE:HOMING\nSTATE:READY | POS_STEPS=384 | TARGET_STEPS=384\n")
    assert wait(lambda: dev.state == pr.STATE_READY)


def test_reset_lines_are_released_and_boot_garbage_is_ignored():
    dev, ser, _ = make()
    assert ser.dtr is False and ser.rts is False                 # как в рабочем скрипте: линии сброса неактивны
    ser.feed(b"\xff\xfe boot garbage \x00\x01\nSTATE:READY | POS_STEPS=384\n")
    assert wait(lambda: dev.state == pr.STATE_READY)
    assert all(m.startswith(("STATE:", "WARN:", "ERR:", "порт")) for m in dev.messages)
    dev.disconnect()


def test_no_commands_until_ready_then_throttled_with_deadband_and_keepalive():
    dev, ser, clock = make()
    dev.set_targets([0.5, 0.8, 0.5, 0.5])
    for _ in range(5):
        dev.update(0.004)
    assert ser.tx == []                                   # прошивка ещё не готова
    ser.feed("STATE:HOMING\n")
    assert wait(lambda: dev.state == pr.STATE_HOMING)
    dev.update(0.004)
    assert ser.tx == []                                   # во время калибровки тоже
    ser.feed("STATE:READY | POS_STEPS=384 | TARGET_STEPS=384\n")
    assert wait(lambda: dev.state == pr.STATE_READY)
    dev.set_targets([0.5, 0.8, 0.5, 0.5]); dev.update(0.004)
    first = f"P:{fr.target_mm(0.8):.2f}"
    assert ser.tx == [first]
    for _ in range(10):                                   # тот же такт: без повторов
        dev.update(0.004)
    assert len(ser.tx) == 1
    clock.t += 0.03                                        # изменение цели меньше мёртвой зоны (0.12 мм) — не отправляется
    dev.set_targets([0.5, 0.8 + 0.05 / fr.SPAN_MM, 0.5, 0.5]); dev.update(0.004)
    assert len(ser.tx) == 1
    clock.t += 0.03                                        # а изменение больше — отправляется
    dev.set_targets([0.5, 0.8 + 0.5 / fr.SPAN_MM, 0.5, 0.5]); dev.update(0.004)
    assert len(ser.tx) == 2 and ser.tx[1] != first
    clock.t += 0.45                                        # keep-alive до тайм-аута прошивки 1.5 с
    dev.update(0.004)
    assert len(ser.tx) == 3 and ser.tx[2] == ser.tx[1]
    dev.disconnect()


def test_exact_neutral_and_edges_are_sent_even_inside_deadband():
    dev, ser, clock = make()
    ready(dev, ser)
    clock.t += 0.1
    dev.set_targets([0.5, 0.5 + 0.1 / fr.SPAN_MM, 0.5, 0.5]); dev.update(0.004)        # на 0.1 мм выше нейтрали
    assert ser.tx[-1] == f"P:{fr.NEUTRAL_MM + 0.1:.2f}"
    clock.t += 0.1
    dev.set_targets([0.5, 0.5, 0.5, 0.5]); dev.update(0.004)                          # возврат ровно в нейтраль
    assert ser.tx[-1] == f"P:{fr.NEUTRAL_MM:.2f}" and fr.firmware_steps(float(ser.tx[-1][2:])) == 384
    dev.disconnect()


def test_all_commands_follow_firmware_grammar_and_limits():
    dev, ser, clock = make()
    ready(dev, ser)
    for n in (-3.0, 0.0, 0.25, 0.5, 0.75, 1.0, 9.0):
        clock.t += 0.05
        dev.set_targets([0.5, n, 0.5, 0.5]); dev.update(0.004)
    dev.start_homing(); dev.enable(); dev.estop(); dev.disconnect()
    assert ser.tx and all(GRAMMAR.match(c) for c in ser.tx), ser.tx
    for c in ser.tx:
        if c.startswith("P:"):
            assert fr.LIMIT_MIN_MM <= float(c[2:]) <= fr.LIMIT_MAX_MM


def test_estop_blocks_motion_until_enable_and_disconnect_centers():
    dev, ser, clock = make()
    ready(dev, ser)
    dev.estop()
    assert dev.state == pr.STATE_ESTOP and ser.tx.count("STOP") == 2
    n_before = len(ser.tx)
    clock.t += 0.5
    dev.set_targets([0.5, 0.9, 0.5, 0.5]); dev.update(0.004)
    assert len(ser.tx) == n_before                         # после E-STOP целей нет
    dev.enable()
    assert ser.tx[-1] == "C" and dev.state == pr.STATE_READY
    clock.t += 0.1
    dev.update(0.004)
    assert ser.tx[-1].startswith("P:")
    dev.disconnect()
    assert ser.tx[-1] == "C" and ser.closed


def test_firmware_stop_message_and_errors_are_reported():
    dev, ser, _ = make()
    ser.feed("STATE:READY\nWARN:TOP_LIMIT\nWARN:DIR_AUTO_FLIPPED\n"); assert wait(lambda: dev.flags & pr.FLAG_LIMIT)
    ser.feed("STATE:STOPPED\n"); assert wait(lambda: dev.state == pr.STATE_ESTOP)
    ser.feed("ERR:HOME_TIMEOUT\n"); assert wait(lambda: dev.state == pr.STATE_FAULT)
    assert dev.last_message == "ERR:HOME_TIMEOUT"
    dev.disconnect()


def test_board_reset_during_work_is_followed():
    dev, ser, clock = make()
    ready(dev, ser)
    dev.set_targets([0.5, 0.9, 0.5, 0.5]); dev.update(0.004)
    ser.feed("STATE:HOMING\n")                             # питание «мигнуло»: плата перезапустилась и калибруется
    assert wait(lambda: dev.state == pr.STATE_HOMING)
    n = len(ser.tx); clock.t += 0.5
    dev.update(0.004)
    assert len(ser.tx) == n                                # во время калибровки команды не шлём
    ser.feed("STATE:READY\n"); assert wait(lambda: dev.state == pr.STATE_READY)
    dev.disconnect()


def test_assume_ready_when_board_did_not_reset():
    dev, ser, clock = make(assume_ready_after_s=6.0)
    dev.update(0.004)
    assert dev.state == pr.STATE_IDLE
    clock.t += 6.5
    dev.update(0.004)
    assert dev.state in (pr.STATE_READY, pr.STATE_RUNNING)
    dev.disconnect()


def test_estimated_position_follows_target_with_speed_limit():
    dev, ser, clock = make(est_speed_mm_s=100.0)
    ready(dev, ser)
    dev.set_targets([0.5, 1.0, 0.5, 0.5])
    for _ in range(50):
        clock.t += 0.004; dev.update(0.004)                # 0.2 с -> не более 20 мм
    assert fr.NEUTRAL_MM < dev._est_mm <= fr.NEUTRAL_MM + 20.0 + 1e-6
    for _ in range(400):
        clock.t += 0.004; dev.update(0.004)
    assert dev._est_mm == pytest.approx(fr.LIMIT_MAX_MM, abs=1e-6)
    assert dev.positions[0] == 0.5 and dev.positions[1] == pytest.approx(1.0, abs=0.02)
    dev.disconnect()


# ------------------------------------------------------------------ устойчивость
def test_sender_thread_sends_without_engine_calls_and_stops_on_disconnect():
    dev, ser, _ = make(threaded=True)
    ready(dev, ser)
    dev.set_targets([0.5, 0.8, 0.5, 0.5])
    assert wait(lambda: any(c.startswith("P:") for c in ser.tx), 1.0)       # отправка идёт сама, update() не вызывался
    dev.disconnect()
    n = len(ser.tx); time.sleep(0.1)
    assert len(ser.tx) == n and not dev._run


def test_link_loss_on_write_and_read_is_reported_not_raised():
    dev, ser, _ = make(threaded=True)
    ready(dev, ser)
    dev.set_targets([0.5, 0.8, 0.5, 0.5])
    ser.fail_write = True
    assert wait(lambda: not dev.connected, 1.5)
    assert dev.state == pr.STATE_FAULT and "СВЯЗЬ" in dev.last_message
    dev.set_targets([0.5, 0.2, 0.5, 0.5]); dev.update(0.004)               # вызовы после потери связи безопасны
    dev.disconnect()
    dev2, ser2, _ = make(threaded=True)
    ser2.fail_read = True
    assert wait(lambda: not dev2.connected, 1.5) and "СВЯЗЬ" in dev2.last_message
    dev2.disconnect()


# ------------------------------------------------------------------ интеграция в движок
def test_engine_drives_actuator_and_keeps_neutral_when_disarmed():
    ser = FakeSerial()
    eng = MotionEngine(AppConfig())
    eng.start()
    try:
        eng.use_device("fr_actuator", "COM9", 115200, serial_factory=lambda p, b: ser)
        ser.feed("STATE:HOMING\nSTATE:READY | POS_STEPS=384 | TARGET_STEPS=384\n")
        assert wait(lambda: eng.snapshot().hw_connected and eng.snapshot().device_state == pr.STATE_READY, 3.0)
        eng.set_mode(MODE_MANUAL); eng.set_manual_pose(Pose(roll=-5))     # правый поворот: правый борт вверх
        time.sleep(0.8)
        ps = [float(c[2:]) for c in ser.tx if c.startswith("P:")]
        assert ps and all(abs(v - fr.NEUTRAL_MM) < 0.02 for v in ps)         # платформа выключена: только нейтраль
        eng.set_armed(True)
        assert wait(lambda: any(c.startswith("P:") and float(c[2:]) > fr.NEUTRAL_MM + 1.0 for c in ser.tx), 3.0)
        s = eng.snapshot()
        assert s.hw_slots == (1,) and s.hw_estimated and s.device_message.startswith("STATE:READY")
        assert s.positions[1] > 0.5
        assert all(GRAMMAR.match(c) for c in ser.tx)
        eng.estop()
        assert wait(lambda: "STOP" in ser.tx)
        n = len(ser.tx); time.sleep(0.3)
        assert not any(c.startswith("P:") for c in ser.tx[n:])
        eng.start_homing()
        assert wait(lambda: "H" in ser.tx)
    finally:
        eng.stop(); eng.join(2)


def test_engine_loop_is_not_blocked_by_a_slow_serial_port():
    ser = FakeSerial()
    ser.write_delay = 0.4                                   # порт «завис» на запись
    eng = MotionEngine(AppConfig())
    eng.start()
    try:
        eng.use_device("fr_actuator", "COM9", 115200, serial_factory=lambda p, b: ser)
        ser.feed("STATE:READY\n")
        assert wait(lambda: eng.snapshot().device_state == pr.STATE_READY, 3.0)
        eng.set_mode(MODE_SYNTH); eng.set_armed(True)
        time.sleep(1.5)
        assert eng.snapshot().loop_hz > 150                 # цикл движка не зависит от записи в порт
    finally:
        eng.stop(); eng.join(3)


def test_engine_in_game_like_run_is_smooth_and_bounded():
    """Синтетическая «поездка» (как игра): команды в границах, редкие, без больших скачков, цель следует за 3D-моделью."""
    ser = FakeSerial()
    eng = MotionEngine(AppConfig())
    eng.start()
    try:
        eng.use_device("fr_actuator", "COM9", 115200, serial_factory=lambda p, b: ser)
        ser.feed("STATE:READY\n")
        assert wait(lambda: eng.snapshot().device_state == pr.STATE_READY, 3.0)
        eng.set_mode(MODE_SYNTH); eng.set_armed(True)
        t0 = time.time(); samples = []
        while time.time() - t0 < 6.0:
            s = eng.snapshot()
            if s.targets:
                samples.append((fr.target_mm(s.targets[1]), len([c for c in ser.tx if c.startswith("P:")])))
            time.sleep(0.02)
        ps = [float(c[2:]) for c in ser.tx if c.startswith("P:")]
        assert len(ps) > 20 and all(fr.LIMIT_MIN_MM <= v <= fr.LIMIT_MAX_MM for v in ps)
        assert len(ps) <= 55 * 7                                    # не чаще 50 команд в секунду
        assert max(ps) - min(ps) > 2.0                              # актуатор действительно двигается
        jumps = [abs(b - a) for a, b in zip(ps, ps[1:])]
        assert max(jumps) < 8.0                                     # нет резких скачков цели
        assert all(GRAMMAR.match(c) for c in ser.tx)
        # последняя команда близка к текущей цели модели (задержка фильтров и мёртвая зона ≪ хода)
        assert abs(ps[-1] - fr.target_mm(eng.snapshot().targets[1])) < 6.0
    finally:
        eng.stop(); eng.join(2)


def test_fr_config_roundtrip(tmp_path):
    cfg = AppConfig()
    cfg.fr.invert, cfg.fr.gain, cfg.fr.deadband = True, 1.5, 0.2
    p = save_config(cfg, tmp_path / "c.json")
    c2 = load_config(p)
    assert c2.fr.invert is True and c2.fr.gain == 1.5 and c2.fr.deadband == 0.2 and c2.fr.slot == 2
    assert AppConfig().fr.est_speed == 80.0 and AppConfig().fr.deadband == 0.12
