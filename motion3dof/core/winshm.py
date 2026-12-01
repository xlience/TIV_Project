"""Чтение именованной shared memory Windows через WinAPI (ctypes).

Почему не mmap.mmap(-1, size, tagname=...): он СОЗДАЁТ блок, если его нет,
и тогда невозможно понять, запущена ли игра (мы бы читали свои же нули).
OpenFileMappingW только открывает существующий блок и возвращает NULL,
если игра его ещё не создала.
"""
from __future__ import annotations

import ctypes
import sys

IS_WINDOWS = sys.platform == "win32"

FILE_MAP_READ = 0x0004

if IS_WINDOWS:
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _OpenFileMappingW = _k32.OpenFileMappingW
    _OpenFileMappingW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    _OpenFileMappingW.restype = wintypes.HANDLE

    _MapViewOfFile = _k32.MapViewOfFile
    _MapViewOfFile.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                               wintypes.DWORD, ctypes.c_size_t)
    _MapViewOfFile.restype = wintypes.LPVOID

    _UnmapViewOfFile = _k32.UnmapViewOfFile
    _UnmapViewOfFile.argtypes = (wintypes.LPCVOID,)
    _UnmapViewOfFile.restype = wintypes.BOOL

    _CloseHandle = _k32.CloseHandle
    _CloseHandle.argtypes = (wintypes.HANDLE,)
    _CloseHandle.restype = wintypes.BOOL


class SharedMemoryView:
    """Окно только для чтения на первые `size` байт именованного блока."""

    def __init__(self, name: str, size: int):
        self.name = name
        self.size = size
        self._handle = None
        self._ptr = None

    @property
    def is_open(self) -> bool:
        return self._ptr is not None

    def open(self) -> bool:
        if self.is_open:
            return True
        if not IS_WINDOWS:
            return False
        h = _OpenFileMappingW(FILE_MAP_READ, False, self.name)
        if not h:
            return False  # блока нет: игра не запущена или ещё грузится
        ptr = _MapViewOfFile(h, FILE_MAP_READ, 0, 0, self.size)
        if not ptr:
            _CloseHandle(h)
            return False
        self._handle, self._ptr = h, ptr
        return True

    def read_into(self, struct: ctypes.Structure) -> None:
        """Копирует ctypes.sizeof(struct) байт из блока в struct."""
        if not self.is_open:
            raise RuntimeError(f"{self.name} не открыт")
        ctypes.memmove(ctypes.addressof(struct), self._ptr, ctypes.sizeof(struct))

    def read_into_at(self, struct: ctypes.Structure, offset: int) -> None:
        """Копирует sizeof(struct) байт, начиная со смещения offset блока."""
        if not self.is_open:
            raise RuntimeError(f"{self.name} не открыт")
        if offset < 0 or offset + ctypes.sizeof(struct) > self.size:
            raise ValueError("чтение за пределами окна блока")
        ctypes.memmove(ctypes.addressof(struct), self._ptr + offset, ctypes.sizeof(struct))

    def read_int32(self, offset: int = 0) -> int:
        if not self.is_open:
            raise RuntimeError(f"{self.name} не открыт")
        return ctypes.c_int32.from_address(self._ptr + offset).value

    def close(self) -> None:
        if IS_WINDOWS:
            if self._ptr:
                _UnmapViewOfFile(self._ptr)
            if self._handle:
                _CloseHandle(self._handle)
        self._ptr = None
        self._handle = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
