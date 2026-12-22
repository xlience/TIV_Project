"""Автоопределение запущенной игры по списку процессов.

Работает в своём потоке: на Windows обход процессов через psutil
занимает десятки миллисекунд, и в цикле движения это дало бы рывки.
"""
from __future__ import annotations

import threading

from .games import GameInfo, find_by_process

try:
    import psutil
except ImportError:          # без psutil автоопределение просто не работает
    psutil = None


def scan_running_game() -> GameInfo | None:
    if psutil is None:
        return None
    for proc in psutil.process_iter(["name"]):
        name = proc.info.get("name")
        if not name:
            continue
        game = find_by_process(name)
        if game:
            return game
    return None


class GameDetector(threading.Thread):
    def __init__(self, interval: float = 1.5):
        super().__init__(name="GameDetector", daemon=True)
        self.interval = interval
        self._stop_evt = threading.Event()
        self._lock = threading.Lock()
        self._game: GameInfo | None = None

    @property
    def game(self) -> GameInfo | None:
        with self._lock:
            return self._game

    def run(self):
        while not self._stop_evt.is_set():
            try:
                g = scan_running_game()
            except Exception:
                g = None
            with self._lock:
                self._game = g
            self._stop_evt.wait(self.interval)

    def stop(self):
        self._stop_evt.set()
