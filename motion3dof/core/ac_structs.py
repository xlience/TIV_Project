"""Начало структур shared memory игр Assetto Corsa.

Мы описываем только ПРЕФИКС структур: поля до finalFF у физики и
packetId/status у графики. У AC1, ACC и AC EVO этот префикс совпадает
(для EVO порядок полей сверен с крейтом kerb, src/ac_evo/structs.rs).
Хвосты структур в разных играх различаются, поэтому дальше мы не читаем:
для движения платформы хватает префикса, а смещения не «поедут».

Все поля 4-байтные, поэтому выравнивание совпадает с #pragma pack(4)
из официального SharedFileOut.h.
"""
from __future__ import annotations

import ctypes

c_float = ctypes.c_float
c_int = ctypes.c_int32

AC_STATUS_OFF = 0
AC_STATUS_REPLAY = 1
AC_STATUS_LIVE = 2
AC_STATUS_PAUSE = 3


class PhysicsPrefix(ctypes.Structure):
    _pack_ = 4
    _fields_ = [
        ("packetId", c_int),
        ("gas", c_float),
        ("brake", c_float),
        ("fuel", c_float),
        ("gear", c_int),
        ("rpms", c_int),
        ("steerAngle", c_float),
        ("speedKmh", c_float),
        ("velocity", c_float * 3),
        ("accG", c_float * 3),            # [0]=поперечное, [1]=вертикальное, [2]=продольное, в g
        ("wheelSlip", c_float * 4),
        ("wheelLoad", c_float * 4),
        ("wheelsPressure", c_float * 4),
        ("wheelAngularSpeed", c_float * 4),
        ("tyreWear", c_float * 4),
        ("tyreDirtyLevel", c_float * 4),
        ("tyreCoreTemperature", c_float * 4),
        ("camberRAD", c_float * 4),
        ("suspensionTravel", c_float * 4),  # метры, FL FR RL RR
        ("drs", c_float),
        ("tc", c_float),
        ("heading", c_float),               # рад
        ("pitch", c_float),                 # рад, наклон кузова (вместе с уклоном дороги)
        ("roll", c_float),                  # рад
        ("cgHeight", c_float),
        ("carDamage", c_float * 5),
        ("numberOfTyresOut", c_int),
        ("pitLimiterOn", c_int),
        ("abs", c_float),
        ("kersCharge", c_float),
        ("kersInput", c_float),
        ("autoShifterOn", c_int),
        ("rideHeight", c_float * 2),
        ("turboBoost", c_float),
        ("ballast", c_float),
        ("airDensity", c_float),
        ("airTemp", c_float),
        ("roadTemp", c_float),
        ("localAngularVel", c_float * 3),   # рад/с в системе машины
        ("finalFF", c_float),
    ]


class GraphicsPrefix(ctypes.Structure):
    _pack_ = 4
    _fields_ = [
        ("packetId", c_int),
        ("status", c_int),   # AC_STATUS_*
    ]
