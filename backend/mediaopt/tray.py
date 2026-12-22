"""The icon next to the clock, and running as the person who is signed in.

``MediaOptimizerTray.exe`` starts the app in a hidden process of its own and ends it again. The two hold a pipe
between them, so the app also stops, in good order, if this program disappears. If the background service runs
instead, the icon only opens and pauses that.

    (nothing)   start if needed, and open the browser. This is the Start menu entry
    --quiet     the same without the browser, for signing in to Windows
    --quit      close a running icon and the app with it, and wait until both have ended
    --startup   start with Windows from now on; --forget: no more
    --bring-in  only move the data of a copy started by hand, for the background service (see movein.py)

Everything here is for Windows. ``Runner`` has no window, so it can be tested.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import winreg
from collections.abc import Callable
from pathlib import Path

import pywintypes
import win32api
import win32con
import win32event
import win32gui
import winerror
from win32com.shell import shell, shellcon

from .config import Settings, app_root, cli_command, runtime_executable
from .startup_window import StartupWindow

_local_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open

TITLE = "Media Optimizer"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"  # Task Manager's switch
STOP_SECONDS = 60
_ICON_EVENT, _REFRESH = win32con.WM_USER + 20, win32con.WM_USER + 21
_OPEN_REQUEST = win32con.WM_APP + 1
_MESSAGE_CLICKED = win32con.WM_USER + 5
_OPEN, _PAUSE, _STARTUP, _MODE, _QUIT = 1, 2, 3, 4, 5


# ---- starting with Windows ---------------------------------------------------
def starts_with_windows() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, TITLE)
    except OSError:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY) as k:
            return winreg.QueryValueEx(k, TITLE)[0][0] % 2 == 0  # odd: switched off in Task Manager
    except (OSError, IndexError, TypeError):
        return True


def _startup_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --quiet'
    return subprocess.list2cmdline(cli_command("tray", "--quiet", gui=True))


def start_with_windows(on: bool) -> None:
    for key, value in ((APPROVED_KEY, None), (RUN_KEY, _startup_command() if on else None)):
        try:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
                if value:
                    winreg.SetValueEx(k, TITLE, 0, winreg.REG_SZ, value)
                else:
                    winreg.DeleteValue(k, TITLE)
        except FileNotFoundError:
            pass


# ---- the app -----------------------------------------------------------------
class Runner:
    """Starts, watches and ends the app."""

    def __init__(self, settings: Settings, command: list[str] | None = None):
        self.url = f"http://127.0.0.1:{settings.port}"
        self.command = command or cli_command("run", gui=False)
        self.process: subprocess.Popen | None = None
        self._restarts: list[float] = []
        self.progress: tuple[str, int, int] | None = None
        self.notify: Callable[[], None] | None = None

    def status(self) -> dict | None:
        """What the app says about itself, or None if it does not answer."""
        try:
            with _local_open(f"{self.url}/api/system/status", timeout=10) as r:
                s = json.load(r)
            return s if isinstance(s, dict) and "workers_running" in s else None
        except (OSError, ValueError):
            return None

    def pause(self, on: bool) -> None:
        request = urllib.request.Request(f"{self.url}/api/system/pause?paused={str(on).lower()}", method="POST")
        _local_open(request, timeout=10).close()

    def start(self) -> None:
        self.progress = None
        self.process = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, creationflags=0x08000000,
                                        env=dict(os.environ, MEDIAOPT_TRAY_PROGRESS="1"))
        threading.Thread(target=self._read_progress, args=(self.process,), daemon=True).start()

    def _read_progress(self, child: subprocess.Popen) -> None:
        # This private pipe belongs to this launch. Old or partial records cannot survive a restart.
        with child.stdout as stream:
            for line in stream:
                if child is not self.process:
                    return
                try:
                    title, done, total = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if (not isinstance(title, str) or type(done) is not int or type(total) is not int
                        or not 0 <= done <= total):
                    continue
                self.progress = (title, done, total)
                if self.notify:
                    with contextlib.suppress(pywintypes.error):
                        self.notify()

    def wait_until_ready(self, seconds: float = 60) -> dict | None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if s := self.status():
                return s
            if self.process and self.process.poll() is not None:
                return None
            time.sleep(0.3)
        return None

    def restart_if_ended(self) -> bool:
        """False when it keeps ending, so that it is not started for ever."""
        if not self.process or self.process.poll() is None:
            return True
        now = time.monotonic()
        self._restarts = [t for t in self._restarts if now - t < 600]
        if len(self._restarts) >= 3:
            return False
        self._restarts.append(now)
        self.start()
        return True

    def stop(self, seconds: float = STOP_SECONDS) -> None:
        p, self.process = self.process, None
        if not p:
            return
        try:
            p.stdin.close()  # the app ends when the pipe closes
        except OSError:
            pass
        try:
            p.wait(seconds)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


def summary(status: dict | None) -> str:
    if not status:
        return "not answering"
    if status.get("paused"):
        return "paused"
    queue = status.get("counts", {}).get("queue", 0)
    if status.get("held"):
        return "waiting"
    return f"{queue} video{'' if queue == 1 else 's'} in the queue" if queue else "nothing to convert"


# ---- the icon ----------------------------------------------------------------
def _ask(text: str, icon: int = win32con.MB_ICONQUESTION, owner: int = 0) -> bool:
    flags = win32con.MB_YESNO | icon | win32con.MB_SETFOREGROUND
    return win32gui.MessageBox(owner, text, TITLE, flags) == win32con.IDYES


def _tell(text: str, icon: int = win32con.MB_ICONINFORMATION, owner: int = 0) -> None:
    win32gui.MessageBox(owner, text, TITLE, win32con.MB_OK | icon | win32con.MB_SETFOREGROUND)


def _as_administrator(arguments: str) -> bool:
    """Run the installed program once with administrator rights. Windows asks the user first."""
    exe = runtime_executable(gui=False)
    params = arguments if getattr(sys, "frozen", False) else f"-m mediaopt {arguments}"
    try:
        started = shell.ShellExecuteEx(
            fMask=shellcon.SEE_MASK_NOCLOSEPROCESS, lpVerb="runas", nShow=win32con.SW_HIDE,
            lpDirectory=str(exe.parent),
            lpFile=str(exe), lpParameters=params)
    except pywintypes.error:
        return False  # "No" in the Windows question
    win32event.WaitForSingleObject(started["hProcess"], win32event.INFINITE)
    from win32process import GetExitCodeProcess
    return GetExitCodeProcess(started["hProcess"]) == 0


class Tray:
    def __init__(self, settings: Settings, runner: Runner, window_class: str):
        self.settings, self.runner = settings, runner
        self.last: dict | None = None
        self.busy = False
        self.pending_open = False
        self.startup: StartupWindow | None = None
        self._stop = threading.Event()
        self._taskbar = win32gui.RegisterWindowMessage("TaskbarCreated")  # Explorer started again
        wc = win32gui.WNDCLASS()
        wc.lpszClassName, wc.hInstance = window_class, win32api.GetModuleHandle(None)
        wc.lpfnWndProc = {
            win32con.WM_DESTROY: self._destroyed, win32con.WM_CLOSE: self._closed, win32con.WM_COMMAND: self._command,
            win32con.WM_QUERYENDSESSION: lambda *_: 1, win32con.WM_ENDSESSION: self._signed_out,
            _ICON_EVENT: self._clicked, _REFRESH: self._refresh, _OPEN_REQUEST: self._request_open,
            self._taskbar: self._show}
        win32gui.RegisterClass(wc)
        self.window = win32gui.CreateWindow(window_class, TITLE, 0, 0, 0, 0, 0, 0, 0, wc.hInstance, None)
        self._window_class = window_class
        self.startup_failed = False
        self.runner.notify = lambda: win32gui.PostMessage(self.window, _REFRESH, 0, 0)
        self._image = self._load_image()
        self._shown = False
        self._show()

    # ---- showing ---------------------------------------------------------
    @staticmethod
    def _load_image() -> int:
        root = app_root()
        ico = (root / "mediaopt.ico") if root is not None else (
            Path(__file__).resolve().parents[2] / "packaging" / "mediaopt.ico")
        if ico.is_file():
            try:
                handle = win32gui.LoadImage(
                    0, str(ico), win32con.IMAGE_ICON, 0, 0, win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE)
                if handle:
                    return handle
            except pywintypes.error:
                pass
        try:
            large, small = win32gui.ExtractIconEx(sys.executable, 0)
            for extra in [*large, *small[1:]]:
                win32gui.DestroyIcon(extra)
            if small:
                return small[0]
        except pywintypes.error:
            pass
        return win32gui.LoadIcon(0, win32con.IDI_APPLICATION)

    def _tip(self) -> str:
        if not self.last and self.runner.progress and not self.startup_failed:
            _, done, total = self.runner.progress
            percent = f" {done * 100 // total}%" if total else ""
            return f"{TITLE} · Checking interrupted work{percent}"
        return f"{TITLE}: {'starting' if self.busy else summary(self.last)}"[:127]

    def _show(self, *_):
        data = (self.window, 0, win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP, _ICON_EVENT, self._image,
                self._tip())
        for _ in range(20):  # right after signing in, the taskbar may not be there yet
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, data)
                self._shown = True
                return 0
            except pywintypes.error:
                time.sleep(0.5)
        return 0

    def _refresh(self, *_):
        if self.last:
            self.runner.progress = None
            if self.startup:
                self.startup.hide()
            if self.pending_open:
                self.open()
        elif self.startup:
            self.startup.update(self.runner.progress, self.startup_failed)
        if self._shown:
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, (self.window, 0, win32gui.NIF_TIP, 0, 0, self._tip()))
            except pywintypes.error:
                pass
        return 0

    def balloon(self, text: str) -> None:
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, (self.window, 0, win32gui.NIF_INFO, 0, 0, "", text, 10000,
                                                            TITLE, win32gui.NIIF_INFO))
        except pywintypes.error:
            pass

    def watch(self) -> None:
        """Keep the text of the icon current, and start the app again if it ended by itself."""
        while not self._stop.wait(5):
            if self.busy:
                continue
            if not self.runner.restart_if_ended():
                self.startup_failed = True
                win32gui.PostMessage(self.window, _REFRESH, 0, 0)
                self.balloon("The app stopped and does not start again. Details are in "
                             f"{self.settings.logs_dir / 'app.log'}")
                return
            self.last = self.runner.status()
            if self._stop.is_set():
                return
            win32gui.PostMessage(self.window, _REFRESH, 0, 0)

    # ---- using -----------------------------------------------------------
    @property
    def is_service(self) -> bool:
        return bool(self.last and self.last.get("service"))

    def _request_open(self, *_):
        self.open()
        return 0

    def open(self) -> None:
        if self.last:
            self.pending_open = False
            os.startfile(self.runner.url)
            return
        self.pending_open = True
        try:
            if not self.startup:
                self.startup = StartupWindow(self._window_class, self._image)
            self.startup.update(self.runner.progress, self.startup_failed)
            self.startup.show()
        except (OSError, pywintypes.error):
            self.balloon("Media Optimizer is starting. Please wait for the dashboard to open.")

    def _clicked(self, _window, _message, _w, event):
        if event in (win32con.WM_LBUTTONUP, _MESSAGE_CLICKED):
            self.open()
        elif event == win32con.WM_RBUTTONUP:
            self._menu()
        return 0

    def _menu(self) -> None:
        if not self.busy and self.last:
            self.last = self.runner.status()
        paused = bool(self.last and self.last.get("paused"))
        menu = win32gui.CreatePopupMenu()

        def add(number: int, text: str, flags: int = 0) -> None:
            win32gui.AppendMenu(menu, win32con.MF_STRING | flags, number, text)
        off = 0 if self.last and not self.busy else win32con.MF_GRAYED
        add(_OPEN, "Open Media Optimizer")
        win32gui.SetMenuDefaultItem(menu, _OPEN, 0)
        add(_PAUSE, "Resume conversions" if paused else "Pause conversions", off)
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        if self.is_service:
            add(_MODE, "Run only when I sign in…", off)
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
            add(_QUIT, "Close this icon")
        else:
            add(_STARTUP, "Start with Windows", win32con.MF_CHECKED if starts_with_windows() else 0)
            add(_MODE, "Run as a background service…", off)
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
            add(_QUIT, "Quit")
        win32gui.SetForegroundWindow(self.window)  # otherwise the menu stays open after a click elsewhere
        x, y = win32gui.GetCursorPos()
        win32gui.TrackPopupMenu(menu, win32con.TPM_RIGHTBUTTON, x, y, 0, self.window, None)
        win32gui.PostMessage(self.window, win32con.WM_NULL, 0, 0)
        win32gui.DestroyMenu(menu)

    def _command(self, _window, _message, w, _l):
        action = {_OPEN: self.open, _PAUSE: self._toggle_pause, _MODE: self._change_mode, _QUIT: self._ask_quit,
                  _STARTUP: lambda: start_with_windows(not starts_with_windows())}.get(win32api.LOWORD(w))
        if action:
            try:
                action()
            except (OSError, pywintypes.error) as e:
                _tell(f"That did not work: {e}", win32con.MB_ICONWARNING)
        return 0

    def _toggle_pause(self) -> None:
        on = not (self.last or {}).get("paused")
        self.runner.pause(on)
        self.last = self.runner.status()
        self._refresh()

    def _converting(self) -> bool:
        try:
            with _local_open(f"{self.runner.url}/api/queue?status=preparing,converting,verifying,replacing",
                                        timeout=10) as r:
                return bool(json.load(r))
        except (OSError, ValueError):
            return False

    def _ask_quit(self) -> None:
        if not self.last and (self.runner.progress or self.busy) and not self.startup_failed:
            if not _ask("Startup is still in progress. Quitting can restart recovery next time.\n\nQuit anyway?"):
                return
        elif not self.is_service and self._converting() and not _ask(
                "A video is being converted. If you quit now, it starts again from the beginning the next time.\n\n"
                "Quit anyway?"):
            return
        win32gui.PostMessage(self.window, win32con.WM_CLOSE, 0, 0)

    def _change_mode(self) -> None:
        to_service = not self.is_service
        text = ("Run Media Optimizer as a background service?\n\n"
                "It then also runs when nobody is signed in. It uses its own Windows account, which cannot open "
                "folders on another computer until you give it access. The steps are in docs\\INSTALL.md. Passwords "
                "and keys have to be entered again in Settings."
                if to_service else
                "Run Media Optimizer only while you are signed in?\n\n"
                "It then runs as you and can open the same network drives as you, without a password. Passwords and "
                "keys that you entered for the background service have to be entered again in Settings.")
        if not _ask(text + "\n\nYour libraries and history stay. A conversion that is running starts again from the "
                           "beginning. Windows asks for permission next."):
            return
        self.busy = True
        self._refresh()
        try:
            self._switch_mode(to_service)
        except OSError as e:
            _tell(f"Could not switch modes: {e}", win32con.MB_ICONWARNING)
            if not self.runner.status():
                self.runner.start()
        finally:
            self.busy = False
            self._refresh()

    def _switch_mode(self, to_service: bool) -> None:
        self.runner.stop()
        from . import folders
        if to_service and any((self.settings.data_dir / "journal").glob("*.json")):
            self.runner.start()
            _tell("Resolve pending file recovery before switching to service mode.", win32con.MB_ICONWARNING)
            return
        # The elevated process consumes these hints only after Windows grants consent.
        if to_service:
            pending = self.settings.data_dir / "service-drives"
            pending.mkdir(exist_ok=True)
            try:
                folders.save_drives(pending, folders.my_drives())
                done = _as_administrator("mode service")
            finally:
                with contextlib.suppress(OSError):
                    (pending / folders.DRIVES_FILE).unlink(missing_ok=True)
                    pending.rmdir()
        else:
            done = _as_administrator("mode signin")
        if done and to_service:
            start_with_windows(False)
        else:
            if done:
                start_with_windows(True)
            if not self.runner.status():  # refused, or not a service any more
                self.runner.start()
        self.last = self.runner.wait_until_ready()
        if done:
            self.balloon("It now runs in the background, also when nobody is signed in." if to_service else
                         "It now runs while you are signed in.")
        else:
            _tell("Nothing was changed.", win32con.MB_ICONWARNING)

    # ---- ending ----------------------------------------------------------
    def _closed(self, *_):
        win32gui.DestroyWindow(self.window)
        return 0

    def _signed_out(self, _window, _message, ending, _l):
        if ending:
            self.runner.stop(4)  # Windows waits only a few seconds
        return 0

    def _destroyed(self, *_):
        self._stop.set()
        if self.startup:
            self.startup.destroy()
        if self._shown:
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self.window, 0))
            except pywintypes.error:
                pass
        self.runner.stop()
        win32gui.PostQuitMessage(0)
        return 0


def write_network_paths(settings: Settings) -> None:
    """The service cannot see M: and the like, so the libraries get their network address."""
    from . import folders, movein
    from .db import Database
    drives = folders.my_drives()
    if not drives:
        return
    folders.save_drives(settings.data_dir, drives)
    if settings.db_path.exists() and not any((settings.data_dir / "journal").glob("*.json")):
        db = Database(settings.db_path)
        try:
            movein.use_network_paths(db, drives)
        finally:
            db.close()


def _quit_running(window_class: str) -> None:
    window = win32gui.FindWindow(window_class, None)
    if not window:
        return
    import win32process
    pid = win32process.GetWindowThreadProcessId(window)[1]
    process = win32api.OpenProcess(win32con.SYNCHRONIZE, False, pid)
    win32gui.PostMessage(window, win32con.WM_CLOSE, 0, 0)
    if win32event.WaitForSingleObject(process, (STOP_SECONDS + 10) * 1000) != win32event.WAIT_OBJECT_0:
        sys.exit(1)


def _already_running(window_class: str):
    """The lock, or None if another icon has it. It is separate for each person who is signed in."""
    lock = win32event.CreateMutex(None, False, f"Local\\{window_class}")
    return None if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS else lock


def main(arguments: list[str]) -> None:
    settings = Settings()
    window_class = f"MediaOptimizerTray{settings.port}"
    if "--refresh-startup" in arguments:
        # Run in the installing user's session. Preserve absent entries and Task Manager's disabled flag.
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
                winreg.QueryValueEx(k, TITLE)
                winreg.SetValueEx(k, TITLE, 0, winreg.REG_SZ, _startup_command())
        except FileNotFoundError:
            pass
        return
    if "--forget" in arguments or "--startup" in arguments:
        return start_with_windows("--startup" in arguments)
    if "--bring-in" in arguments:
        from .movein import bring_in_mine
        bring_in_mine(settings)
        return write_network_paths(settings)
    if "--quit" in arguments:
        return _quit_running(window_class)
    quiet = "--quiet" in arguments
    ctypes.windll.user32.SetProcessDPIAware()
    runner = Runner(settings)
    lock = _already_running(window_class)
    if not lock:
        if not quiet:
            # Forward repeated launches to the existing icon instead of opening a dead URL.
            for _ in range(100):
                window = win32gui.FindWindow(window_class, TITLE)
                if window:
                    win32gui.PostMessage(window, _OPEN_REQUEST, 0, 0)
                    break
                time.sleep(0.1)
        return None
    if not (running := runner.status()):
        from .movein import bring_in_mine
        try:
            bring_in_mine(settings)
        except Exception as e:  # the app still starts; the older data stays where it is and is tried again next time
            _tell("The settings of the copy you started by hand could not be brought over, and are still where they "
                  f"were. The app starts without them.\n\n{type(e).__name__}: {e}", win32con.MB_ICONWARNING)
        runner.start()
    tray = Tray(settings, runner, window_class)
    tray.last = running
    tray.busy = not running
    if not quiet:
        tray.open()

    def ready() -> None:
        tray.last = running or runner.wait_until_ready()
        if tray._stop.is_set():
            return
        tray.busy = False
        win32gui.PostMessage(tray.window, _REFRESH, 0, 0)
        if not tray.last and not runner.progress:
            tray.balloon(f"Still waiting for Media Optimizer. Details are in {settings.logs_dir / 'app.log'}")
        tray.watch()
    threading.Thread(target=ready, daemon=True).start()
    win32gui.PumpMessages()
