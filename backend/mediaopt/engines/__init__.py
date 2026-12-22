"""Adapters for the independent external engines (HandBrakeCLI, FFprobe, FFmpeg).

These programs are invoked as separate executables through their documented
command-line interfaces. No engine code is linked, copied or modified.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from ..config import app_root

# Programs installed by winget for all users. The service may start before Windows knows the new PATH.
_WINGET_LINKS = r"C:\Program Files\WinGet\Links"
_WINDOWS_HINTS = {
    "HandBrakeCLI": [
        r"C:\Program Files\HandBrake\HandBrakeCLI.exe",
        r"C:\Program Files\HandBrakeCLI\HandBrakeCLI.exe",
    ],
    "ffprobe": [r"C:\Program Files\ffmpeg\bin\ffprobe.exe"],
    "ffmpeg": [r"C:\Program Files\ffmpeg\bin\ffmpeg.exe"],
    "mkvpropedit": [r"C:\Program Files\MKVToolNix\mkvpropedit.exe"],
    "mkvmerge": [r"C:\Program Files\MKVToolNix\mkvmerge.exe"],
}


def find_executable(name: str, override: str | None = None, data_dir: Path | None = None) -> str | None:
    """Installed services must never inherit an interactive user's executable search path."""
    root = app_root()
    packaged = root is not None
    protected = sys.platform == "win32" and os.environ.get("MEDIAOPT_SERVICE") == "1"
    if sys.platform == "win32" and packaged:
        import ctypes
        protected = protected or bool(ctypes.windll.shell32.IsUserAnAdmin())
    if override and not protected:
        return override if Path(override).is_file() else shutil.which(override)
    exe = name + (".exe" if sys.platform == "win32" else "")
    if root is not None:
        for candidate in (root / "bin" / exe, root / exe):
            if candidate.is_file():
                return str(candidate)
    if sys.platform == "win32":
        base = Path(os.environ.get("ProgramFiles", r"C:\Program Files")).resolve()
        candidates = [Path(x) for x in _WINDOWS_HINTS.get(name, [])]
        candidates.append(Path(_WINGET_LINKS) / exe)
        if protected and override:
            candidates.insert(0, Path(override))
        for path in candidates:
            if path.is_file() and path.resolve().is_relative_to(base):
                return str(path.resolve())
    if protected:
        return None
    # Personal installations are available only in the non-elevated interactive session.
    found = shutil.which(name)
    if found:
        return found
    if not packaged and data_dir and (managed := data_dir / "tools" / exe).is_file():
        return str(managed)
    return None
