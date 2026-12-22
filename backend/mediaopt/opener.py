"""Open a file for the person at this computer: in Explorer, or in their video player."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import paths
from .config import Settings

_IGNORED_CLASSES = frozenset({"Progman", "Shell_TrayWnd", "WorkerW"})
_POPEN = subprocess.Popen


def available(settings: Settings) -> bool:
    """The service has no desktop, and a browser on another computer would not see the window."""
    return sys.platform == "win32" and not settings.is_service and settings.host in ("127.0.0.1", "localhost", "::1")


def _find_target_window(windows: list[tuple[int, str, str, bool]], before: set[int], folder_name: str,
                        play: bool) -> int | None:
    """Pick the Explorer or player window to raise.

    Each entry in ``windows`` is ``(hwnd, class_name, title, is_visible)``.
    """
    if play:
        for hwnd, cls, title, visible in windows:
            if visible and hwnd not in before and title and cls not in _IGNORED_CLASSES:
                return hwnd
        return None
    for hwnd, cls, _title, visible in windows:
        if visible and cls == "CabinetWClass" and hwnd not in before:
            return hwnd
    needle = folder_name.strip().lower()
    if needle:
        for hwnd, cls, title, _visible in windows:
            if cls == "CabinetWClass" and needle in title.lower():
                return hwnd
    return None


def _list_windows() -> list[tuple[int, str, str, bool]]:
    import win32gui
    found: list[tuple[int, str, str, bool]] = []

    def visit(hwnd: int, _extra: object) -> bool:
        try:
            cls = win32gui.GetClassName(hwnd)
            title = win32gui.GetWindowText(hwnd)
            visible = bool(win32gui.IsWindowVisible(hwnd))
            found.append((hwnd, cls, title, visible))
        except Exception:
            pass
        return True

    win32gui.EnumWindows(visit, None)
    return found


def _activate(hwnd: int) -> None:
    import win32con
    import win32gui
    import win32process
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    fg = win32gui.GetForegroundWindow()
    cur_tid = win32process.GetWindowThreadProcessId(fg)[0] if fg else 0
    tgt_tid = win32process.GetWindowThreadProcessId(hwnd)[0]
    attached = False
    try:
        if cur_tid and tgt_tid and cur_tid != tgt_tid:
            win32process.AttachThreadInput(cur_tid, tgt_tid, True)
            attached = True
        win32gui.BringWindowToTop(hwnd)
        win32gui.SetForegroundWindow(hwnd)
        flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW
        win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0, flags)
        win32gui.SetWindowPos(hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0, flags)
    finally:
        if attached:
            try:
                win32process.AttachThreadInput(cur_tid, tgt_tid, False)
            except Exception:
                pass


def _bring_to_front(before: set[int], folder_name: str, play: bool) -> None:
    deadline = time.monotonic() + 2.5
    try:
        while time.monotonic() < deadline:
            target = _find_target_window(_list_windows(), before, folder_name, play)
            if target:
                _activate(target)
                return
            time.sleep(0.1)
    except Exception:
        pass


def show(path: str, play: bool) -> None:
    path = os.path.normpath(path)
    subtitle = not play and path.lower().endswith((".srt", ".ass", ".ssa", ".vtt", ".sub"))
    if not (paths.is_video(path) or subtitle) or '"' in path:  # never start a program
        raise ValueError("not a video or subtitle file")
    before: set[int] = set()
    if sys.platform == "win32":
        try:
            before = {hwnd for hwnd, _cls, _title, visible in _list_windows() if visible}
        except Exception:
            before = set()
    # Explorer does the opening, so that a player does not end together with this app. It needs its own quoting.
    explorer = os.path.join(os.environ.get("SystemRoot", "C:/Windows"), "explorer.exe")
    proc = subprocess.Popen(f'"{explorer}" "{path}"' if play else f'"{explorer}" /select,"{path}"')
    if sys.platform == "win32" and isinstance(proc, _POPEN):
        folder_name = Path(path).parent.name
        threading.Thread(target=_bring_to_front, args=(before, folder_name, play), daemon=True).start()
