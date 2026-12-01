"""Исследование и чтение памяти игры (только чтение) — для игр без телеметрии.

Задача: найти в старой одиночной игре адреса, где лежат скорость, обороты,
флаг нитро, и потом читать их в реальном времени. Метод тот же, что у
«сканеров значений»: снять значения, изменить ситуацию в игре (разогнаться,
остановиться), оставить только те адреса, чьё значение ведёт себя так же.

Ограничения и безопасность:
  * только ReadProcessMemory: ничего не пишем в игру и не внедряем код;
  * для онлайн-игр и игр с античитом НЕ использовать (можно получить бан);
    предназначено для одиночных офлайн-игр.
Весь Windows-код внутри WinProcessMemory; сканер работает с любым
MemoryBackend, поэтому проверяется тестами без игры.
"""
from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass

import numpy as np

IS_WINDOWS = sys.platform == "win32"

DTYPES = {"float32": np.dtype("<f4"), "int32": np.dtype("<i4"),
          "uint16": np.dtype("<u2"), "uint8": np.dtype("u1")}
CHUNK = 1 << 20          # читаем регионы по 1 МиБ
BLOCK = 1 << 16          # при повторном скане читаем окнами по 64 КиБ


@dataclass(frozen=True)
class Region:
    base: int
    size: int


class MemoryBackend:
    def read(self, address: int, size: int) -> bytes | None: raise NotImplementedError
    def regions(self) -> list[Region]: raise NotImplementedError
    def alive(self) -> bool: return True
    def close(self) -> None: pass


class ScanTooBroad(Exception):
    """Совпадений слишком много: уточните значение или сделайте скан во время езды."""


# ------------------------------------------------------------------ Windows
class WinProcessMemory(MemoryBackend):
    PROCESS_VM_READ = 0x0010
    PROCESS_QUERY_INFORMATION = 0x0400
    MEM_COMMIT = 0x1000
    WRITABLE = {0x04, 0x08, 0x40, 0x80}      # RW, WRITECOPY, EXEC_RW, EXEC_WRITECOPY
    PAGE_GUARD = 0x100

    class _MBI(ctypes.Structure):
        _fields_ = [("BaseAddress", ctypes.c_void_p), ("AllocationBase", ctypes.c_void_p),
                    ("AllocationProtect", ctypes.c_uint32), ("PartitionId", ctypes.c_uint16),
                    ("RegionSize", ctypes.c_size_t), ("State", ctypes.c_uint32),
                    ("Protect", ctypes.c_uint32), ("Type", ctypes.c_uint32)]

    def __init__(self):
        if not IS_WINDOWS:
            raise RuntimeError("Чтение памяти процессов доступно только в Windows")
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = ctypes.c_void_p
        k.ReadProcessMemory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                        ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
        k.VirtualQueryEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                     ctypes.POINTER(self._MBI), ctypes.c_size_t]
        k.VirtualQueryEx.restype = ctypes.c_size_t
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        self._k = k
        self._h = None
        self.pid = 0
        self._max_addr = 0x7FFF0000

    @staticmethod
    def find_pid(exe_name: str) -> int:
        import psutil
        low = exe_name.lower()
        for p in psutil.process_iter(["name"]):
            if (p.info.get("name") or "").lower() == low:
                return p.pid
        return 0

    def attach(self, exe_name: str) -> bool:
        self.close()
        pid = self.find_pid(exe_name)
        if not pid:
            return False
        h = self._k.OpenProcess(self.PROCESS_VM_READ | self.PROCESS_QUERY_INFORMATION, False, pid)
        if not h:
            return False                      # нет прав (игра запущена от администратора?)
        self._h, self.pid = h, pid
        wow = ctypes.c_int(0)
        if self._k.IsWow64Process(ctypes.c_void_p(h), ctypes.byref(wow)) and wow.value:
            self._max_addr = 0xFFFF0000       # 32-битная игра в 64-битной Windows
        else:
            self._max_addr = 0x7FFFFFFEFFFF
        return True

    def alive(self) -> bool:
        if not self._h:
            return False
        code = ctypes.c_uint32()
        self._k.GetExitCodeProcess(ctypes.c_void_p(self._h), ctypes.byref(code))
        return code.value == 259              # STILL_ACTIVE

    def read(self, address: int, size: int) -> bytes | None:
        if not self._h:
            return None
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t(0)
        ok = self._k.ReadProcessMemory(ctypes.c_void_p(self._h), ctypes.c_void_p(address),
                                       buf, size, ctypes.byref(got))
        if not ok and got.value == 0:
            return None
        return buf.raw[:got.value] if got.value != size else buf.raw

    def regions(self) -> list[Region]:
        out, addr, mbi = [], 0x10000, self._MBI()
        while addr < self._max_addr:
            if not self._k.VirtualQueryEx(ctypes.c_void_p(self._h), ctypes.c_void_p(addr),
                                          ctypes.byref(mbi), ctypes.sizeof(mbi)):
                break
            size = mbi.RegionSize
            if (mbi.State == self.MEM_COMMIT and mbi.Protect in self.WRITABLE
                    and not mbi.Protect & self.PAGE_GUARD):
                out.append(Region(mbi.BaseAddress or addr, size))
            addr = (mbi.BaseAddress or addr) + size
        return out

    def close(self) -> None:
        if self._h:
            self._k.CloseHandle(ctypes.c_void_p(self._h))
        self._h, self.pid = None, 0


# ------------------------------------------------------------------ сканер
class Scanner:
    """Поиск значений: первый скан + последовательные фильтры."""

    def __init__(self, mem: MemoryBackend, dtype: str = "float32",
                 max_candidates: int = 20_000_000):
        self.mem, self.dt = mem, DTYPES[dtype]
        self.dtype_name = dtype
        self.max_candidates = max_candidates
        self.addrs = np.empty(0, dtype=np.uint64)
        self.values = np.empty(0, dtype=self.dt)

    @property
    def count(self) -> int:
        return len(self.addrs)

    def reset(self) -> None:
        self.addrs = np.empty(0, dtype=np.uint64)
        self.values = np.empty(0, dtype=self.dt)

    def _plausible(self, arr: np.ndarray) -> np.ndarray:
        if self.dt.kind == "f":
            return np.isfinite(arr) & (np.abs(arr) < 1e7)
        return np.ones(arr.shape, dtype=bool)

    def first_scan(self, exact: float | None = None, tol: float = 0.0,
                   skip_zero: bool = True) -> int:
        """exact=None — «неизвестное значение» (все правдоподобные, обычно без нулей)."""
        sz = self.dt.itemsize
        addr_parts, val_parts, total = [], [], 0
        for reg in self.mem.regions():
            off = 0
            while off < reg.size:
                n = min(CHUNK, reg.size - off)
                n -= n % sz
                if n <= 0:
                    break
                buf = self.mem.read(reg.base + off, n)
                if buf is None or len(buf) < sz:
                    off += max(n, sz)
                    continue
                arr = np.frombuffer(buf[: len(buf) - len(buf) % sz], dtype=self.dt)
                mask = self._plausible(arr)
                if exact is not None:
                    mask &= np.abs(arr.astype(np.float64) - exact) <= tol
                elif skip_zero:
                    mask &= arr != 0
                idx = np.nonzero(mask)[0]
                if idx.size:
                    total += idx.size
                    if total > self.max_candidates:
                        raise ScanTooBroad(f"найдено больше {self.max_candidates:,} значений")
                    addr_parts.append(reg.base + off + idx.astype(np.uint64) * sz)
                    val_parts.append(arr[idx].copy())
                off += n
        self.addrs = np.concatenate(addr_parts) if addr_parts else np.empty(0, np.uint64)
        self.values = np.concatenate(val_parts) if val_parts else np.empty(0, self.dt)
        return self.count

    def read_current(self, addrs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Текущие значения по адресам; вторая часть — маска «прочитано»."""
        sz = self.dt.itemsize
        out = np.zeros(len(addrs), dtype=self.dt)
        ok = np.zeros(len(addrs), dtype=bool)
        if not len(addrs):
            return out, ok
        blocks = (addrs >> np.uint64(16)).astype(np.uint64)
        for b in np.unique(blocks):
            sel = np.nonzero(blocks == b)[0]
            base = int(b) << 16
            buf = self.mem.read(base, BLOCK + sz)
            if buf is None:
                buf = self.mem.read(base, BLOCK)
            if buf is None:
                continue
            raw = np.frombuffer(buf, dtype=np.uint8)
            offs = (addrs[sel] - np.uint64(base)).astype(np.int64)
            good = offs + sz <= len(raw)
            sel, offs = sel[good], offs[good]
            if not len(sel):
                continue
            gathered = raw[offs[:, None] + np.arange(sz)]
            out[sel] = np.ascontiguousarray(gathered).view(self.dt).reshape(-1)
            ok[sel] = True
        return out, ok

    def next_scan(self, mode: str, value: float | None = None, tol: float = 0.0) -> int:
        """mode: changed | unchanged | increased | decreased | exact | between."""
        cur, ok = self.read_current(self.addrs)
        old = self.values
        if self.dt.kind == "f":
            ok &= np.isfinite(cur)
        a, b = cur.astype(np.float64), old.astype(np.float64)
        if mode == "changed":
            keep = a != b
        elif mode == "unchanged":
            keep = a == b
        elif mode == "increased":
            keep = a > b
        elif mode == "decreased":
            keep = a < b
        elif mode == "exact":
            keep = np.abs(a - float(value)) <= tol
        else:
            raise ValueError(mode)
        keep &= ok
        self.addrs, self.values = self.addrs[keep], cur[keep]
        return self.count

    def top(self, n: int = 200) -> list[tuple[int, float]]:
        cur, ok = self.read_current(self.addrs[:n])
        return [(int(a), float(v)) for a, v, k in zip(self.addrs[:n], cur, ok) if k]


# ------------------------------------------------------------------ слежение
ROLES = ("speed_kmh", "rpm", "nitro", "other")


def parse_address(text) -> int | None:
    """Адрес всегда шестнадцатеричный ('0x4A3B20' или '4A3B20'), как в отладчиках."""
    t = str(text).strip().lower()
    if t.startswith("0x"):
        t = t[2:]
    try:
        return int(t, 16)
    except ValueError:
        return None


@dataclass
class WatchValues:
    values: dict           # label -> float
    speed_kmh: float | None = None
    rpm: float | None = None
    nitro: bool = False


class MemoryWatcher:
    """Читает сохранённые адреса: [{label, address, type, role, scale}]."""

    def __init__(self, mem: MemoryBackend, entries: list[dict]):
        self.mem = mem
        self.entries = []
        for e in entries:
            addr = parse_address(e.get("address", ""))
            dtype = e.get("type", "float32")
            if addr is not None and dtype in DTYPES:
                self.entries.append((e.get("label", hex(addr)), addr, DTYPES[dtype],
                                     e.get("role", "other"), float(e.get("scale", 1.0))))

    def read(self) -> WatchValues:
        out = WatchValues(values={})
        for label, addr, dt, role, scale in self.entries:
            buf = self.mem.read(addr, dt.itemsize)
            if buf is None or len(buf) < dt.itemsize:
                continue
            v = float(np.frombuffer(buf, dtype=dt)[0])
            if dt.kind == "f" and not np.isfinite(v):
                continue
            v *= scale
            out.values[label] = v
            if role == "speed_kmh":
                out.speed_kmh = v
            elif role == "rpm":
                out.rpm = v
            elif role == "nitro":
                out.nitro = out.nitro or v > 0.5
        return out
