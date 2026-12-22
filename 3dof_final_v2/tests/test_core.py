import ctypes
import math
import random
import time

import pytest

from motion3dof.core import ac_structs as acs
from motion3dof.core import kinematics as kin
from motion3dof.core import protocol as pr
from motion3dof.core.config import AppConfig, Geometry, CueingParams, load_config, save_config
from motion3dof.core.cueing import MotionCueing, Pose
from motion3dof.core.device import SimulatedPlatform
from motion3dof.core.engine import MODE_MANUAL, MODE_SIGNAL, MODE_SYNTH, MotionEngine, SignalParams
from motion3dof.core.filters import Biquad
from motion3dof.core.games import find_by_process
from motion3dof.core.telemetry import STATUS_LIVE, STATUS_PAUSE, SyntheticSource, TelemetryFrame


def test_struct_offsets_match_sharedfileout_h():
    # смещения из официального SharedFileOut.h (AC1/ACC) — и тот же порядок у EVO
    P = acs.PhysicsPrefix
    assert P.packetId.offset == 0
    assert P.speedKmh.offset == 28
    assert P.accG.offset == 44
    assert P.suspensionTravel.offset == 4 * (8 + 3 + 3 + 4 * 8)
    assert P.heading.offset == P.suspensionTravel.offset + 16 + 8
    assert P.localAngularVel.offset == P.finalFF.offset - 12
    assert acs.GraphicsPrefix.status.offset == 4


def test_game_by_process():
    assert find_by_process("speed2.exe").key == "nfsu2"
    assert find_by_process("AC2-Win64-Shipping.exe").key == "acc"
    assert find_by_process("AssettoCorsaEVO.exe").key == "acevo"
    assert find_by_process("acs.exe").key == "ac"
    assert find_by_process("notepad.exe") is None


def test_biquad_lowpass_dc_and_highpass_washout():
    lp, hp = Biquad("lp", 1.0, 250), Biquad("hp", 0.6, 250)
    for _ in range(2500):     # 10 с постоянного сигнала
        y_lp, y_hp = lp(1.0), hp(1.0)
    assert abs(y_lp - 1.0) < 1e-3       # НЧ пропускает постоянную составляющую
    assert abs(y_hp) < 1e-3             # ВЧ «вымывает» её в ноль


def _frame(**kw):
    return TelemetryFrame(status=STATUS_LIVE, **kw)


def test_cueing_right_turn_drops_left_side():
    # единые оси: acc_lat > 0 — правый поворот; roll < 0 — левый борт вниз
    c = MotionCueing(CueingParams(), 250)
    poses = [c.update(_frame(acc_lat=1.2)) for _ in range(750)]
    assert min(p.roll for p in poses) < -3
    c = MotionCueing(CueingParams(), 250)
    poses = [c.update(_frame(acc_lat=-1.2)) for _ in range(750)]
    assert max(p.roll for p in poses) > 3


def test_cueing_braking_pitches_nose_down_and_limits():
    c = MotionCueing(CueingParams(), 250)
    poses = [c.update(_frame(acc_long=-1.5)) for _ in range(750)]
    assert min(p.pitch for p in poses) < -3
    assert all(abs(p.pitch) <= CueingParams().max_pitch + 1e-6 for p in poses)


def test_cueing_fades_out_on_pause():
    c = MotionCueing(CueingParams(), 250)
    for _ in range(500):
        c.update(_frame(acc_long=1.0))
    pause = TelemetryFrame(status=STATUS_PAUSE, acc_long=1.0)
    for _ in range(500):
        p = c.update(pause)
    assert abs(p.pitch) < 0.05 and c.fade == 0.0


def test_kinematics_roundtrip():
    g = Geometry()
    rnd = random.Random(1)
    for _ in range(200):
        pose = Pose(rnd.uniform(-6, 6), rnd.uniform(-6, 6), rnd.uniform(-20, 20))
        acts = kin.inverse(pose, g)
        if any(a.saturated for a in acts):
            continue
        back = kin.forward([a.normalized for a in acts], g)
        assert back.pitch == pytest.approx(pose.pitch, abs=1e-6)
        assert back.roll == pytest.approx(pose.roll, abs=1e-6)
        assert back.heave == pytest.approx(pose.heave, abs=1e-6)


def test_kinematics_directions_four_corners():
    g = Geometry()  # 1 перед-лево, 2 перед-право, 3 зад-лево, 4 зад-право
    assert g.n == 4
    up = kin.inverse(Pose(pitch=3), g)             # нос вверх: передние выше нейтрали
    assert up[0].normalized > 0.5 and up[1].normalized > 0.5
    assert up[2].normalized < 0.5 and up[3].normalized < 0.5
    left = kin.inverse(Pose(roll=3), g)            # левый борт вверх: приводы 1 и 3 (слева)
    assert left[0].normalized > 0.5 > left[1].normalized
    assert left[2].normalized > 0.5 > left[3].normalized
    assert kin.inverse(Pose(heave=200), g)[0].saturated


def test_plane_error_detects_twist():
    g = Geometry()
    ok = [a.normalized for a in kin.inverse(Pose(3, 2, 10), g)]
    assert kin.plane_error_mm(ok, g) == pytest.approx(0.0, abs=1e-9)
    twisted = list(ok)
    twisted[3] += 0.1                              # один привод отстал на 10 мм
    assert kin.plane_error_mm(twisted, g) > 2.0


def test_geometry_validity():
    assert kin.geometry_is_valid(Geometry())
    line = Geometry(a1_y=0, a2_y=0, a3_y=0, a4_y=0)
    assert not kin.geometry_is_valid(line)


def test_protocol_roundtrip_and_noise():
    pkt = pr.encode_command(7, pr.CMD_SET_POS, [0.0, 0.5, 1.0, 0.25])
    assert len(pkt) == pr.CMD_LEN == 13 and pkt[:2] == pr.SYNC_CMD
    assert len(pr.encode_command(1, pr.CMD_SET_POS, [0.1, 0.2, 0.3])) == 13     # недостающий слот — нейтраль
    st = pr.Status(3, pr.STATE_RUNNING, (0.25, 0.5, 0.75, 1.0), pr.FLAG_LIMIT, 100)
    raw = b"\x00\xAA\x13" + pr.encode_status(st) + b"\xAA" + pr.encode_status(st)
    parser = pr.StatusParser()
    got = []
    for i in range(0, len(raw), 3):           # приходит кусками
        got += parser.feed(raw[i:i + 3])
    assert len(got) == 2
    assert got[0].positions[0] == pytest.approx(0.25, abs=1e-4) and got[0].positions[3] == pytest.approx(1.0, abs=1e-4)
    bad = bytearray(pr.encode_status(st)); bad[5] ^= 0xFF
    assert pr.StatusParser().feed(bytes(bad)) == []


def test_simulator_homing_and_speed_limit():
    d = SimulatedPlatform(full_stroke_speed=1.0, lag=0)
    d.start_homing()
    for _ in range(10000):
        d.update(0.004)
        if d.state == pr.STATE_READY:
            break
    assert d.state == pr.STATE_READY and d.calibration and d.homing_progress == 100
    d.set_targets([1.0] * 4)
    d.update(0.1)
    assert d.positions[0] == pytest.approx(0.6)   # 1.0 хода/с * 0.1 с


def test_config_roundtrip(tmp_path):
    cfg = AppConfig()
    cfg.geometry.stroke = 150
    cfg.cueing.invert_sway = True
    cfg.indirect.key_nitro = "B"
    cfg.watches = [{"label": "speed", "address": "0x4A3B20", "type": "float32", "role": "speed_kmh"}]
    p = save_config(cfg, tmp_path / "c.json")
    c2 = load_config(p)
    assert c2.geometry.stroke == 150 and c2.cueing.invert_sway is True
    assert c2.indirect.key_nitro == "B" and c2.watches[0]["address"] == "0x4A3B20"
    assert not getattr(c2, "migrated", False)


def test_old_config_is_migrated(tmp_path):
    import json
    old = tmp_path / "old.json"
    old.write_text(json.dumps({"cueing": {"invert_sway": True, "surge_tilt": 9.0, "body_angle_gain": 0.3},
                               "geometry": {"stroke": 120.0}}), encoding="utf-8")
    c = load_config(old)
    assert c.cueing.invert_sway is False and c.cueing.body_angle_gain == 0.0   # сброшено
    assert c.cueing.surge_tilt == 9.0                                         # прочие настройки сохранены
    assert c.geometry.stroke == 225.0 and c.cueing.max_pitch == 5.0           # геометрия и пределы — по спецификации
    assert c.migrated


def test_synthetic_source_has_events():
    s = SyntheticSource()
    longs = [s._profile(t / 10)[0] for t in range(400)]
    assert min(longs) < -1 and max(longs) > 0.3


def test_engine_runs_all_modes():
    eng = MotionEngine(AppConfig())
    eng.start()
    try:
        eng.set_mode(MODE_SYNTH); time.sleep(1.5)
        s = eng.snapshot()
        assert s.loop_hz > 150 and s.frame is not None and not s.error
        eng.set_mode(MODE_MANUAL); eng.set_manual_pose(Pose(pitch=2)); time.sleep(1.5)
        s = eng.snapshot()
        # мягкий предел pitch ±5° слегка сжимает уставку 2° (≈1.9°)
        assert s.target_pose.pitch == pytest.approx(1.9, abs=0.3) and s.actual_pose.pitch > 1.2
        eng.set_signal(SignalParams(axis="roll", amplitude=1.0, freq=1.0)); eng.set_mode(MODE_SIGNAL)
        time.sleep(0.6)
        assert abs(eng.snapshot().target_pose.roll) > 0
        eng.estop(); time.sleep(0.1)
        assert eng.snapshot().device_state == pr.STATE_ESTOP
    finally:
        eng.stop(); eng.join(2)


# ------------------------------------------------------------------ спецификация платформы
def test_spec_defaults():
    from motion3dof.core.config import Geometry
    g = Geometry()
    assert g.n == 4 and g.plate_length == 1350 and g.plate_width == 580
    assert g.stroke == 225 and g.mech_stroke == 250 and g.reserve_mm == pytest.approx(12.5)
    assert g.max_speed == 500 and g.mass_kg == 220 and g.max_mass_kg == 250
    assert g.cog_from_front == pytest.approx(0.6)


def test_default_pose_limits_fit_working_stroke():
    # худший случай: pitch, roll и heave на пределах одновременно — ни один привод не выходит за рабочий ход
    from motion3dof.core.config import CueingParams, Geometry
    g, c = Geometry(), CueingParams()
    worst = kin.worst_case_stroke_mm(g, c.max_pitch, c.max_roll, c.max_heave)
    assert worst <= g.stroke / 2
    assert worst + g.reserve_mm <= g.mech_stroke / 2           # и до механического упора остаётся запас


def test_pose_limits_never_saturate_actuators():
    from motion3dof.core.config import CueingParams, Geometry
    from motion3dof.core.filters import soft_limit
    g, c = Geometry(), CueingParams()
    for sp in (-1, 0, 1):
        for sr in (-1, 0, 1):
            for sh in (-1, 0, 1):
                pose = Pose(sp * c.max_pitch, sr * c.max_roll, sh * c.max_heave)
                assert not any(a.saturated for a in kin.inverse(pose, g))
    assert abs(soft_limit(100.0, c.max_pitch)) <= c.max_pitch


def test_static_loads_match_statics():
    from motion3dof.core.config import Geometry
    from motion3dof.core.loads import G as g0, cog_position_mm, static_loads_n
    g = Geometry()
    loads = static_loads_n(g, 220, 0.6)
    assert sum(loads) == pytest.approx(220 * g0, rel=1e-9)
    assert loads[0] == pytest.approx(loads[1]) and loads[2] == pytest.approx(loads[3])
    assert sum(loads[2:]) == pytest.approx(0.6 * 220 * g0, rel=1e-9)   # ЦТ на 60 % от передней опоры -> зад несёт 60 %
    assert cog_position_mm(g)[0] == pytest.approx(600 - 0.6 * 1200)
    assert static_loads_n(g, 220, 0.5)[0] == pytest.approx(220 * g0 / 4)


def test_drive_report_flags_nema17_as_insufficient():
    from motion3dof.core.config import Geometry
    from motion3dof.core.loads import drive_report
    r = drive_report(Geometry(), 250, 0.7, lead_mm=8.0, efficiency=0.4, motor_torque_nm=0.59, supply_w=120)
    assert not r.torque_ok and not r.power_ok
    assert r.peak_force_n > 1000 and r.mech_power_w > 1000
    # условный «достаточный» привод: большой момент и мощность
    big = drive_report(Geometry(), 250, 0.7, lead_mm=20.0, efficiency=0.9, motor_torque_nm=12.0,
                       motor_derate_at_speed=0.8, supply_w=4000)
    assert big.torque_ok and big.power_ok


# ------------------------------------------------------------------ макет
def test_model_limits_fit_working_stroke():
    from dataclasses import replace
    from motion3dof.core.config import CueingParams, Geometry
    from motion3dof.tools.drive_check import MODEL_GEOMETRY, MODEL_LIMITS
    g, c = replace(Geometry(), **MODEL_GEOMETRY), replace(CueingParams(), **MODEL_LIMITS)
    assert g.stroke == 80 and g.mech_stroke == 100 and g.reserve_mm == pytest.approx(10.0)
    assert kin.worst_case_stroke_mm(g, c.max_pitch, c.max_roll, c.max_heave) <= g.stroke / 2
    for sp in (-1, 1):
        for sr in (-1, 1):
            for sh in (-1, 1):
                pose = Pose(sp * c.max_pitch, sr * c.max_roll, sh * c.max_heave)
                assert not any(a.saturated for a in kin.inverse(pose, g))


def test_stepper_capability_model():
    from motion3dof.core.config import Geometry
    from motion3dof.core.loads import actuator_force_limit_n, max_supported_mass_kg, torque_at_rpm
    assert torque_at_rpm(0.35, 0) == pytest.approx(0.35)
    assert torque_at_rpm(0.35, 600) == pytest.approx(0.175)
    assert torque_at_rpm(0.35, 1200) < torque_at_rpm(0.35, 600)
    g = Geometry()
    masses = [max_supported_mass_kg(g, v, 2.0, 0.6, 0.35, lead_mm=8.0, efficiency=0.4) for v in (30, 60, 100, 200)]
    assert masses == sorted(masses, reverse=True) and masses[0] > masses[-1] > 0     # быстрее — легче груз
    f, rpm = actuator_force_limit_n(100, 0.35, 8.0, None, 0.4)
    assert rpm == pytest.approx(750.0) and 40 < f < 60                               # ≈49 Н при 100 мм/с
    # на найденной массе самый нагруженный привод использует ровно половину усилия (запас 2×)
    from motion3dof.core.loads import G, static_loads_n
    m = max_supported_mass_kg(g, 100, 2.0, 0.6, 0.35, lead_mm=8.0, efficiency=0.4)
    assert max(static_loads_n(g, m, 0.6)) * (1 + 2.0 / G) == pytest.approx(f * 0.5, rel=1e-6)


def test_drive_check_model_report_runs():
    from motion3dof.tools.drive_check import model_report
    assert model_report() == 0
