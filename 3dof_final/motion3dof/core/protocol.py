"""Бинарный протокол ПК <-> контроллер платформы (ESP32).

ПК -> МК, 13 байт:
    0xAA 0x55 | seq u8 | cmd u8 | p1 u16 | p2 u16 | p3 u16 | p4 u16 | crc8
    SET_POS: p1..p4 — цели приводов 0..65535 (0.5 = нейтраль = 32768);
    остальные команды: p1..p4 = 0
МК -> ПК, 15 байт (статус, 20–50 раз в секунду и в ответ на команды):
    0xAA 0x56 | seq u8 | state u8 | pos1..pos4 u16 | flags u8 | homing u8 | crc8

Числа little-endian. CRC-8 (полином 0x07, init 0x00) считается по всем
байтам после двух байтов синхронизации и до CRC.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

SYNC_CMD = b"\xAA\x55"
SYNC_STATUS = b"\xAA\x56"

CMD_SET_POS = 0x01
CMD_HOME = 0x02
CMD_ENABLE = 0x03
CMD_DISABLE = 0x04
CMD_ESTOP = 0x05
CMD_PING = 0x06

STATE_IDLE = 0
STATE_HOMING = 1
STATE_READY = 2
STATE_RUNNING = 3
STATE_FAULT = 4
STATE_ESTOP = 5
STATE_NAMES = {0: "ожидание", 1: "калибровка", 2: "готова", 3: "работает", 4: "ошибка", 5: "E-STOP"}

FLAG_WATCHDOG = 0x01      # МК сам увёл платформу в нейтраль: пакеты перестали приходить
FLAG_LIMIT = 0x02         # сработал концевик
FLAG_OVERCURRENT = 0x04

N_SLOTS = 4
CMD_LEN = 13
STATUS_LEN = 15


def crc8(data: bytes, poly: int = 0x07) -> int:
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ poly) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def _u16(n: float) -> int:
    return max(0, min(65535, int(round(n * 65535))))


def encode_command(seq: int, cmd: int, targets: list[float] | None = None) -> bytes:
    if targets:
        t = list(targets)[:N_SLOTS] + [0.5] * (N_SLOTS - len(targets))   # лишние слоты — нейтраль
        vals = [_u16(v) for v in t]
    else:
        vals = [0] * N_SLOTS
    body = struct.pack("<BBHHHH", seq & 0xFF, cmd, *vals)
    return SYNC_CMD + body + bytes([crc8(body)])


@dataclass
class Status:
    seq: int
    state: int
    positions: tuple       # 0..1
    flags: int
    homing_progress: int   # 0..100


def encode_status(st: Status) -> bytes:
    """Для тестов и эмулятора прошивки."""
    body = struct.pack("<BBHHHHBB", st.seq & 0xFF, st.state, *[_u16(p) for p in st.positions],
                       st.flags, st.homing_progress)
    return SYNC_STATUS + body + bytes([crc8(body)])


class StatusParser:
    """Потоковый разбор: кормим любыми кусками байт, получаем готовые Status."""

    def __init__(self):
        self.buf = bytearray()
        self.crc_errors = 0

    def feed(self, data: bytes) -> list[Status]:
        self.buf += data
        out = []
        while True:
            i = self.buf.find(SYNC_STATUS)
            if i < 0:
                del self.buf[:-1]          # последний байт может быть началом синхры
                return out
            if len(self.buf) - i < STATUS_LEN:
                del self.buf[:i]
                return out
            pkt = bytes(self.buf[i:i + STATUS_LEN])
            body = pkt[2:-1]
            if crc8(body) != pkt[-1]:
                self.crc_errors += 1
                del self.buf[:i + 1]       # ложная синхра — сдвигаемся на байт
                continue
            seq, state, p1, p2, p3, p4, flags, hp = struct.unpack("<BBHHHHBB", body)
            out.append(Status(seq, state, tuple(v / 65535 for v in (p1, p2, p3, p4)), flags, hp))
            del self.buf[:i + STATUS_LEN]
