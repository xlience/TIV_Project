"""Реестр поддерживаемых игр.

Здесь в одном месте собрано всё, что отличает игры друг от друга:
Steam AppID (для запуска), имена процессов (для автоопределения)
и префикс имён блоков shared memory (для чтения телеметрии).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class GameInfo:
    key: str                 # внутренний идентификатор
    title: str               # название для GUI
    steam_appid: int         # steam://rungameid/<appid>
    process_names: tuple     # имена .exe (сравниваются без учёта регистра)
    shm_prefix: str          # префикс блоков shared memory: <prefix>physics / graphics / static
    kind: str = "ac_shm"     # ac_shm | indirect (игра без телеметрии)


GAMES: tuple[GameInfo, ...] = (
    GameInfo(
        key="ac",
        title="Assetto Corsa",
        steam_appid=244210,
        process_names=("acs.exe", "acs_x86.exe"),
        shm_prefix="Local\\acpmf_",
    ),
    GameInfo(
        key="acc",
        title="Assetto Corsa Competizione",
        steam_appid=805550,
        process_names=("ac2-win64-shipping.exe",),
        shm_prefix="Local\\acpmf_",
    ),
    GameInfo(
        key="acevo",
        title="Assetto Corsa EVO",
        steam_appid=3058630,
        process_names=("assettocorsaevo.exe",),
        shm_prefix="Local\\acevo_pmf_",
    ),
    GameInfo(
        key="nfsu2",
        title="Need for Speed: Underground 2 (без телеметрии)",
        steam_appid=0,               # не в Steam: запускайте игру сами
        process_names=("speed2.exe",),
        shm_prefix="",
        kind="indirect",
    ),
)

GAMES_BY_KEY = {g.key: g for g in GAMES}


def find_by_process(name: str) -> GameInfo | None:
    low = name.lower()
    for g in GAMES:
        if low in g.process_names:
            return g
    return None
