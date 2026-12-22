"""Run the server: ``python -m mediaopt``.

``python -m mediaopt set-opensubtitles-key`` stores this app's OpenSubtitles API key. It is a
developer step: the site allows one key per application and bans apps that ask each user for one.

The packaged Windows program also has ``service install|remove|start|stop`` and ``mode service|signin``
(see service.py), and starts itself with ``--ffsubsync`` because it has no separate Python to run that
tool with. The tray icon (tray.py) starts it with ``run``: without a window, until the pipe closes.
Opened by hand it hands over to the tray icon.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import uvicorn

from . import __version__
from .api.app import create_app
from .config import Settings


def _set_opensubtitles_key() -> None:
    import getpass

    from . import secrets
    from .providers.opensubtitles import SERVICE

    key = getpass.getpass("OpenSubtitles API key for this app (not shown; leave empty to remove): ").strip()
    if key:
        secrets.set_secret(SERVICE, "api-key", key)
    else:
        secrets.delete_secret(SERVICE, "api-key")
    print("Key saved in the credential store." if key else "Key removed.")


def _ffsubsync(args: list[str]) -> None:
    import warnings

    from ffsubsync.ffsubsync import main as run
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    sys.argv[1:] = args
    sys.exit(run())


def _end_children_with_us() -> None:
    """Windows lets helper programs outlive us, even after a crash, and they would keep files locked."""
    global _job
    import win32api
    import win32job
    _job = win32job.CreateJobObject(None, "")  # closes, and ends its members, when this process ends
    info = win32job.QueryInformationJobObject(_job, win32job.JobObjectExtendedLimitInformation)
    info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(_job, win32job.JobObjectExtendedLimitInformation, info)
    win32job.AssignProcessToJobObject(_job, win32api.GetCurrentProcess())


def make_server(settings: Settings) -> uvicorn.Server:
    if settings.host.lower() not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("Refusing to listen outside localhost. Use 127.0.0.1, localhost or ::1.")
    if sys.platform == "win32":
        _end_children_with_us()
    return uvicorn.Server(uvicorn.Config(create_app(settings), host=settings.host, port=settings.port,
                                         log_level="info", proxy_headers=False, access_log=False,
                                         timeout_graceful_shutdown=5))


def _run_hidden() -> None:
    """Until the program that started this one closes the pipe, or ends."""
    from .logfile import log_to_file
    settings = Settings()
    settings.ensure_dirs()
    pipe = sys.stdin.buffer
    progress = sys.stdout if os.environ.pop("MEDIAOPT_TRAY_PROGRESS", "") == "1" else None
    log_to_file(settings.logs_dir / "app.log")
    server = make_server(settings)
    if progress is not None:
        import json

        def report(title: str, done: int, total: int) -> None:
            print(json.dumps([title, done, total]), file=progress, flush=True)

        server.config.app.state.pool.on_recovery = report

    def wait() -> None:
        pipe.read()
        server.should_exit = True
    threading.Thread(target=wait, daemon=True).start()
    server.run()


def main() -> None:
    if getattr(sys, "frozen", False) and Path(sys.executable).stem == "MediaOptimizerTray":
        from .tray import main as tray
        return tray(sys.argv[1:])
    if sys.argv[1:2] == ["tray"] and sys.platform == "win32":
        from .tray import main as tray
        return tray(sys.argv[2:])
    if sys.argv[1:2] == ["--ffsubsync"]:
        return _ffsubsync(sys.argv[2:])
    if sys.argv[1:] == ["--version"]:
        return print(__version__)
    if sys.argv[1:2] == ["service"] and sys.platform == "win32":
        from .service import command
        return command(" ".join(sys.argv[2:]))
    if sys.argv[1:2] == ["mode"] and sys.platform == "win32":
        from .service import change_mode
        return change_mode(" ".join(sys.argv[2:]))
    if sys.argv[1:] == ["run"]:
        return _run_hidden()
    if sys.argv[1:] == ["set-opensubtitles-key"]:
        return _set_opensubtitles_key()
    if sys.argv[1:]:
        sys.exit("usage: python -m mediaopt [set-opensubtitles-key]")
    icon = Path(sys.executable).with_name("MediaOptimizerTray.exe")
    if getattr(sys, "frozen", False) and icon.exists():
        print("Media Optimizer is now next to the clock, and opens in the browser.")
        os.environ.pop("MEDIAOPT_PORT", None)  # the old starter asked for its own address
        return os.startfile(icon)
    settings = Settings()
    print(f"Media Optimizer on http://{settings.host}:{settings.port}  (data: {settings.data_dir})")
    make_server(settings).run()


if __name__ == "__main__":
    main()
