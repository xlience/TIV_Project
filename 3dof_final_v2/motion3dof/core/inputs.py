"""Ввод игрока как косвенный источник данных: клавиатура, руль (DirectInput/winmm),
геймпад (XInput) и проверка, что окно игры сейчас активно.

Всё Windows-специфичное спрятано в Win32Backend; на другой ОС и в тестах
используется подставной backend. Программа ТОЛЬКО ЧИТАЕТ состояние клавиш и
устройств, ничего не перехватывает и не отправляет в игру.
"""
from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import dataclass

from .config import IndirectParams

IS_WINDOWS = sys.platform == "win32"

_VK = {"LEFT": 0x25, "UP": 0x26, "RIGHT": 0x27, "DOWN": 0x28, "SPACE": 0x20, "SHIFT": 0x10,
       "CTRL": 0x11, "ALT": 0x12, "TAB": 0x09, "ENTER": 0x0D, "ESC": 0x1B}


def vk_code(name: str) -> int | None:
    """'UP', 'N', 'F5', 'NUM4' -> виртуальный код клавиши; None, если имя не распознано."""
    n = name.strip().upper()
    if not n:
        return None
    if n in _VK:
        return _VK[n]
    if len(n) == 1 and (n.isalpha() or n.isdigit()):
        return ord(n)
    if n.startswith("F") and n[1:].isdigit() and 1 <= int(n[1:]) <= 12:
        return 0x70 + int(n[1:]) - 1
    if n.startswith("NUM") and n[3:].isdigit() and 0 <= int(n[3:]) <= 9:
        return 0x60 + int(n[3:])
    return None


@dataclass
class InputState:
    throttle: float = 0.0       # 0..1
    brake: float = 0.0          # 0..1
    steer: float = 0.0          # -1..1, + вправо
    handbrake: bool = False
    nitro: bool = False
    focused: bool = True        # окно игры активно
    device: str = "keyboard"    # откуда взяты руль и педали


class InputBackend:
    """Интерфейс «железа»; по умолчанию — ничего не нажато."""

    def key_down(self, vk: int) -> bool: return False
    def joystick(self, dev_id: int) -> list | None: return None      # оси X,Y,Z,R,U,V в -1..1
    def gamepad(self, dev_id: int = 0) -> tuple | None: return None  # (steer -1..1, throttle 0..1, brake 0..1)
    def foreground_exe(self) -> str: return ""


class Win32Backend(InputBackend):
    def __init__(self):
        if not IS_WINDOWS:
            raise RuntimeError("Win32Backend доступен только в Windows")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._user32.GetAsyncKeyState.restype = ctypes.c_short
        self._winmm = ctypes.WinDLL("winmm")
        self._xinput = None
        for dll in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
            try:
                self._xinput = ctypes.WinDLL(dll)
                break
            except OSError:
                continue
        self._fg_cache = ("", 0.0)

    # ----- клавиатура
    def key_down(self, vk: int) -> bool:
        return bool(self._user32.GetAsyncKeyState(vk) & 0x8000)

    # ----- руль/джойстик (winmm)
    class _JOYINFOEX(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint32) for n in (
            "dwSize", "dwFlags", "dwXpos", "dwYpos", "dwZpos", "dwRpos", "dwUpos", "dwVpos",
            "dwButtons", "dwButtonNumber", "dwPOV", "dwReserved1", "dwReserved2")]

    def joystick(self, dev_id: int) -> list | None:
        info = self._JOYINFOEX()
        info.dwSize = ctypes.sizeof(info)
        info.dwFlags = 0xFF                      # JOY_RETURNALL
        if self._winmm.joyGetPosEx(dev_id, ctypes.byref(info)) != 0:
            return None                          # устройства нет
        raw = (info.dwXpos, info.dwYpos, info.dwZpos, info.dwRpos, info.dwUpos, info.dwVpos)
        return [(v - 32767.5) / 32767.5 for v in raw]

    # ----- геймпад Xbox (XInput)
    class _XSTATE(ctypes.Structure):
        _fields_ = [("packet", ctypes.c_uint32), ("buttons", ctypes.c_uint16),
                    ("lt", ctypes.c_uint8), ("rt", ctypes.c_uint8),
                    ("lx", ctypes.c_int16), ("ly", ctypes.c_int16),
                    ("rx", ctypes.c_int16), ("ry", ctypes.c_int16)]

    def gamepad(self, dev_id: int = 0) -> tuple | None:
        if self._xinput is None:
            return None
        st = self._XSTATE()
        if self._xinput.XInputGetState(dev_id, ctypes.byref(st)) != 0:
            return None
        return (max(-1.0, st.lx / 32767.0), st.rt / 255.0, st.lt / 255.0)

    # ----- какое окно сейчас активно
    def foreground_exe(self) -> str:
        import time
        cached, t = self._fg_cache
        now = time.perf_counter()
        if now - t < 0.2:
            return cached
        name = ""
        hwnd = self._user32.GetForegroundWindow()
        if hwnd:
            pid = ctypes.c_uint32()
            self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            h = self._k32.OpenProcess(0x1000, False, pid.value)   # PROCESS_QUERY_LIMITED_INFORMATION
            if h:
                buf = ctypes.create_unicode_buffer(520)
                size = ctypes.c_uint32(len(buf))
                if self._k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                    name = os.path.basename(buf.value).lower()
                self._k32.CloseHandle(h)
        self._fg_cache = (name, now)
        return name


def _move_toward(x: float, target: float, rate: float, dt: float) -> float:
    step = rate * dt
    return x + max(-step, min(step, target - x))


def _deadzone(v: float, dz: float) -> float:
    if abs(v) <= dz:
        return 0.0
    return (abs(v) - dz) / (1 - dz) * (1 if v > 0 else -1)


class InputSampler:
    """Из «сырых» клавиш/осей делает InputState (плавный руль и педали с клавиатуры)."""

    def __init__(self, params: IndirectParams, backend: InputBackend | None = None):
        self.p = params
        self.backend = backend or (Win32Backend() if IS_WINDOWS else InputBackend())
        self._steer = self._thr = self._brk = 0.0

    def _key(self, name: str) -> bool:
        vk = vk_code(name)
        return bool(vk) and self.backend.key_down(vk)

    def read(self, dt: float) -> InputState:
        p, be = self.p, self.backend
        focused = True
        if p.only_when_focused and p.process_name:
            focused = be.foreground_exe() == p.process_name.lower()

        pressed = (lambda n: self._key(n)) if focused else (lambda n: False)
        kb_thr, kb_brk = pressed(p.key_throttle), pressed(p.key_brake)
        kb_dir = (1 if pressed(p.key_right) else 0) - (1 if pressed(p.key_left) else 0)
        handbrake, nitro = pressed(p.key_handbrake), pressed(p.key_nitro)

        # клавиатура: плавные руль и педали (как «сглаживание» самой игры)
        rate = p.key_steer_rate if kb_dir else p.key_center_rate
        self._steer = _move_toward(self._steer, float(kb_dir), rate, dt)
        self._thr = _move_toward(self._thr, 1.0 if kb_thr else 0.0, p.key_pedal_rate, dt)
        self._brk = _move_toward(self._brk, 1.0 if kb_brk else 0.0, p.key_pedal_rate, dt)
        steer, thr, brk, device = self._steer, self._thr, self._brk, "keyboard"

        if focused and p.input_device == "wheel":
            axes = be.joystick(p.wheel_id)
            if axes is not None:
                device = "wheel"
                s = _deadzone(axes[p.steer_axis], p.steer_deadzone)
                steer = -s if p.invert_steer else s
                if p.throttle_axis >= 0:
                    v = (axes[p.throttle_axis] + 1) / 2
                    thr = 1 - v if p.invert_throttle else v
                if p.brake_axis >= 0:
                    v = (axes[p.brake_axis] + 1) / 2
                    brk = 1 - v if p.invert_brake else v
        elif focused and p.input_device == "gamepad":
            pad = be.gamepad(0)
            if pad is not None:
                device = "gamepad"
                steer, thr, brk = _deadzone(pad[0], p.steer_deadzone), pad[1], pad[2]

        if not focused:
            steer = thr = brk = 0.0
            self._steer = self._thr = self._brk = 0.0
        return InputState(throttle=max(0.0, min(1.0, thr)), brake=max(0.0, min(1.0, brk)),
                          steer=max(-1.0, min(1.0, steer)), handbrake=handbrake, nitro=nitro,
                          focused=focused, device=device)
