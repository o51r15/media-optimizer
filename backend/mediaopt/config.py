"""Application settings and the data directory.

User data (database, logs, journal, recovery copies) always lives outside the
source tree so that development builds, upgrades and reinstalls never touch it.

Resolution order for the data directory:
1. ``MEDIAOPT_DATA_DIR`` environment variable.
2. Windows: ``%PROGRAMDATA%\\MediaOptimizer`` for the installed program, whichever way it
   runs; ``%LOCALAPPDATA%\\MediaOptimizer`` when run from the source tree.
3. Linux/other: ``$XDG_DATA_HOME/mediaoptimizer`` or ``~/.local/share/mediaoptimizer``.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

APP_NAME = "MediaOptimizer"  # working name, see docs/DECISIONS.md
MARKER = "mediaopt-installed.json"


def app_root() -> Path | None:
    """Install root for a packaged app (embedded Python or legacy frozen build), or None from source."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        return Path(meipass) if meipass else None
    parent = Path(sys.executable).resolve().parent.parent
    return parent if (parent / MARKER).is_file() else None


def is_packaged() -> bool:
    return bool(getattr(sys, "frozen", False)) or app_root() is not None


def runtime_executable(gui: bool = False) -> Path:
    """Executable for launching the app: pythonw.exe/python.exe, or legacy MediaOptimizer*.exe when frozen."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).with_name("MediaOptimizerTray.exe" if gui else "MediaOptimizer.exe")
    if sys.platform == "win32":
        cand = Path(sys.executable).with_name("pythonw.exe" if gui else "python.exe")
        if cand.is_file():
            return cand
    return Path(sys.executable)


def cli_command(*args: str, gui: bool = False) -> list[str]:
    """Command line to invoke ``mediaopt`` under the current runtime."""
    exe = str(runtime_executable(gui=gui))
    return [exe, *args] if getattr(sys, "frozen", False) else [exe, "-m", "mediaopt", *args]


def default_data_dir() -> Path:
    env = os.environ.get("MEDIAOPT_DATA_DIR")
    if env:
        return Path(env).expanduser()
    if sys.platform == "win32":
        installed = is_packaged() or os.environ.get("MEDIAOPT_SERVICE") == "1"
        if installed and os.environ.get("PROGRAMDATA"):
            return Path(os.environ["PROGRAMDATA"]) / APP_NAME
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / APP_NAME
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_NAME.lower()


@dataclass
class Settings:
    data_dir: Path = field(default_factory=default_data_dir)
    # Network exposure is off by default (spec §31): bind to localhost only.
    host: str = field(default_factory=lambda: os.environ.get("MEDIAOPT_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(os.environ.get("MEDIAOPT_PORT", "7979")))
    handbrake_path: str | None = field(default_factory=lambda: os.environ.get("MEDIAOPT_HANDBRAKE"))
    ffprobe_path: str | None = field(default_factory=lambda: os.environ.get("MEDIAOPT_FFPROBE"))
    ffmpeg_path: str | None = field(default_factory=lambda: os.environ.get("MEDIAOPT_FFMPEG"))
    # Workers are started by the app unless disabled (tests disable them).
    start_workers: bool = field(
        default_factory=lambda: os.environ.get("MEDIAOPT_NO_WORKERS") != "1"
    )

    @property
    def web_dir(self) -> Path:
        """The built web pages: inside the packaged program, or in the source tree."""
        if os.environ.get("MEDIAOPT_WEB_DIR"):
            return Path(os.environ["MEDIAOPT_WEB_DIR"])
        if (root := app_root()) is not None:
            return root / "web"
        return Path(__file__).resolve().parents[2] / "frontend" / "dist"

    @property
    def is_service(self) -> bool:
        return os.environ.get("MEDIAOPT_SERVICE") == "1"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "mediaopt.db"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def journal_dir(self) -> Path:
        return self.data_dir / "journal"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.logs_dir, self.journal_dir):
            d.mkdir(parents=True, exist_ok=True)
