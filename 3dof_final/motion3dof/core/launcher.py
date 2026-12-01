"""Steam: поиск установки, проверка установленных игр, обложки, запуск."""
from __future__ import annotations

import os
import re
import sys
import webbrowser
from pathlib import Path


def steam_path() -> Path | None:
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
                p, _ = winreg.QueryValueEx(k, "SteamPath")
                path = Path(p)
                if path.exists():
                    return path
        except OSError:
            pass
        for p in (r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"):
            if Path(p).exists():
                return Path(p)
        return None
    p = Path.home() / ".steam" / "steam"
    return p if p.exists() else None


def library_folders(steam: Path | None = None) -> list[Path]:
    """Все библиотеки Steam из steamapps/libraryfolders.vdf."""
    steam = steam or steam_path()
    if not steam:
        return []
    libs = [steam]
    vdf = steam / "steamapps" / "libraryfolders.vdf"
    if vdf.exists():
        text = vdf.read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r'"path"\s+"([^"]+)"', text):
            p = Path(m.group(1).replace("\\\\", "\\"))
            if p not in libs:
                libs.append(p)
    return libs


def is_installed(appid: int, libs: list[Path] | None = None) -> bool:
    for lib in libs if libs is not None else library_folders():
        if (lib / "steamapps" / f"appmanifest_{appid}.acf").exists():
            return True
    return False


def cover_image(appid: int, steam: Path | None = None) -> Path | None:
    """Вертикальная обложка из кеша библиотеки Steam (если Steam её скачал)."""
    steam = steam or steam_path()
    if not steam:
        return None
    cache = steam / "appcache" / "librarycache"
    candidates = [
        cache / f"{appid}_library_600x900.jpg",          # старая раскладка кеша
        cache / str(appid) / "library_600x900.jpg",       # новая раскладка
        cache / f"{appid}_header.jpg",
        cache / str(appid) / "header.jpg",
    ]
    for c in candidates:
        if c.exists():
            return c
    sub = cache / str(appid)
    if sub.is_dir():                                      # в новой раскладке бывают подпапки с хешем
        for c in sub.rglob("library_600x900*.jpg"):
            return c
    return None


def launch(appid: int) -> None:
    url = f"steam://rungameid/{appid}"
    if sys.platform == "win32":
        os.startfile(url)  # noqa: S606 — открываем протокол steam://
    else:
        webbrowser.open(url)
