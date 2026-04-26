"""Runtime helpers for source and PyInstaller builds."""

import os
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
FALLBACK_MPV_DIR = Path(r"C:\mpv")


def app_base_dir() -> Path:
    """Return the directory that contains bundled runtime files."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return PROJECT_ROOT


def resource_path(*parts: str) -> Path:
    return app_base_dir().joinpath(*parts)


def configure_native_paths() -> None:
    candidates = [
        resource_path(),
        resource_path("mpv"),
        FALLBACK_MPV_DIR,
    ]

    existing = [path for path in candidates if path.exists()]
    if not existing:
        return

    os.environ["PATH"] = os.pathsep.join(str(path) for path in existing) + os.pathsep + os.environ.get("PATH", "")

    if hasattr(os, "add_dll_directory"):
        for path in existing:
            try:
                os.add_dll_directory(str(path))
            except Exception:
                pass


def mpv_exe_path() -> str:
    candidates = [
        resource_path("mpv.exe"),
        resource_path("mpv", "mpv.exe"),
        FALLBACK_MPV_DIR / "mpv.exe",
    ]
    for path in candidates:
        if path.exists():
            return str(path)
    return str(candidates[0])
