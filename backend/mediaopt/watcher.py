"""Notice new files in watched libraries and queue them once they are complete.

Change notifications (watchdog) give a fast reaction; a periodic rescan covers network
shares, where notifications are unreliable, and files that arrived while the app was off.

Switching watching on first records everything already in the folder (the baseline).
Only files that appear or change after that count as new. A new file waits until its
size and time have not changed for the library's settle time and no program has it open;
then it is analysed and, if the library allows it, queued.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from . import converted, jobs, pathmap, paths
from .db import Database
from .scanner import Scanner

TICK_SECONDS = 5.0
DEFAULT_RESCAN_MINUTES = 15


@dataclass
class _Pending:
    library_id: int
    size: int = -1
    mtime_ns: int = -1
    since: float = 0.0
    announced: bool = False  # Radarr or Sonarr said it was just imported


def is_free(path: str) -> bool:
    """False while a writer or an exclusive reader has the file open (Windows only; other systems cannot tell)."""
    if sys.platform != "win32":
        return True
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                     wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    # Share with other readers, but exclude active writers.
    handle = kernel32.CreateFileW(path, 0x80000000, 1, None, 3, 0x80, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        return False
    kernel32.CloseHandle(handle)
    return True


class _Handler(FileSystemEventHandler):
    def __init__(self, watcher: Watcher, library_id: int):
        self.watcher, self.library_id = watcher, library_id

    def on_any_event(self, event: FileSystemEvent) -> None:
        if event.event_type not in ("created", "modified", "moved"):
            return
        path = os.fsdecode(getattr(event, "dest_path", "") or event.src_path)
        if event.is_directory:
            if event.event_type != "modified":  # a folder moved in may say nothing about its files
                self.watcher.rescan_soon(self.library_id)
        else:
            self.watcher.add(self.library_id, path)


class Watcher:
    def __init__(self, db: Database, scanner: Scanner, clock: Callable[[], float] = time.monotonic):
        self.db, self.scanner, self._clock = db, scanner, clock
        self._pending: dict[str, _Pending] = {}
        self._next_scan: dict[int, float] = {}
        self._watches: dict[int, tuple[str, object | None]] = {}
        self._observer = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- lifecycle -------------------------------------------------------
    def start(self) -> None:
        self._observer = Observer()
        self._observer.start()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="watcher")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._observer:
            self._observer.stop()
            self._observer.join(timeout=5)
        if self._thread:
            self._thread.join(timeout=10)

    def _loop(self) -> None:
        while not self._stop.wait(TICK_SECONDS):
            try:
                self.tick()
            except Exception as e:  # keep watching whatever happens
                self.db.event("error", "watcher", str(e)[:500])

    # ---- input -----------------------------------------------------------
    def add(self, library_id: int, path: str) -> None:
        """A file may be new. It is checked again once it has settled."""
        if paths.is_video(path) and not paths.looks_incomplete(path) and not os.path.basename(path).startswith("."):
            with self._lock:
                old = self._pending.get(path)
                self._pending[path] = _Pending(library_id, announced=bool(old and old.announced))

    def announce(self, path: str) -> str | None:
        """Radarr or Sonarr imported this file. Returns why it cannot be used, or None."""
        lib = next((x for x in self.db.query("SELECT * FROM libraries WHERE enabled=1")
                    if pathmap.contains(x["root_path"], path)), None)
        if not lib:
            return "it is not in one of the libraries"
        if not paths.is_video(path):
            return "it is not a video file"
        path = pathmap.under_root(path, lib["root_path"])
        if not path or not os.path.isfile(path):
            return f"there is no file at {path}"
        with self._lock:
            self._pending[path] = _Pending(lib["id"], announced=True)
        return None

    def rescan_soon(self, library_id: int) -> None:
        self._next_scan[library_id] = float("-inf")

    def pending(self) -> list[str]:
        with self._lock:
            return sorted(self._pending)

    # ---- work ------------------------------------------------------------
    def tick(self) -> None:
        libs = {x["id"]: x for x in self.db.query("SELECT * FROM libraries WHERE enabled=1")}
        watched = {i: x for i, x in libs.items() if x["watch"]}
        self._sync_watches(watched)
        for lib in watched.values():
            if self._stop.is_set():
                return
            if self._clock() >= self._next_scan.get(lib["id"], float("-inf")):
                self._rescan(lib)
        for r in self.db.query("SELECT path, library_id FROM media_files WHERE arrived=1 AND missing=0"):
            with self._lock:
                self._pending.setdefault(r["path"], _Pending(r["library_id"]))
        with self._lock:
            items = list(self._pending.items())
        for path, p in items:
            if self._stop.is_set():
                return
            try:
                done = p.library_id not in libs or self._settle(libs[p.library_id], path, p)
            except Exception as e:
                self.db.event("warning", "watcher", f"Could not process {path}: {e}"[:500])
                done = True
            if done:
                with self._lock:
                    if self._pending.get(path) is not p:
                        continue
                    self._pending.pop(path, None)
                self.db.execute("UPDATE media_files SET arrived=0 WHERE library_id=? AND path=? AND arrived=1",
                                (p.library_id, path))

    def _sync_watches(self, watched: dict[int, dict]) -> None:
        if not self._observer:
            return
        for lib_id, (root, watch) in list(self._watches.items()):
            if lib_id not in watched or watched[lib_id]["root_path"] != root or not os.path.isdir(root):
                if watch:
                    try:
                        self._observer.unschedule(watch)
                    except (KeyError, OSError):
                        pass
                del self._watches[lib_id]
        for lib_id, lib in watched.items():
            root = lib["root_path"]
            if lib_id in self._watches or not os.path.isdir(root):
                continue
            try:
                watch = self._observer.schedule(_Handler(self, lib_id), root, recursive=True)
            except OSError as e:
                watch = None
                self.db.event("warning", "watcher", f"'{lib['name']}' sends no change notifications ({e}); "
                                                    "it is still rescanned regularly")
            self._watches[lib_id] = (root, watch)

    def _rescan(self, lib: dict) -> None:
        state = self.scanner.states.get(lib["id"])
        if state and state.running:
            return
        self._next_scan[lib["id"]] = self._clock() + self._rescan_seconds()
        if not os.path.isdir(lib["root_path"]):
            return
        # The baseline must hold every file. One that is still being copied changes later, and is new then.
        st = self.scanner.scan(lib["id"], quiet=True, include_recent=not lib["watch_baseline"])
        if st.complete and not lib["watch_baseline"]:
            self.db.execute("UPDATE libraries SET watch_baseline=1 WHERE id=? AND watch=1", (lib["id"],))
            self.db.event("info", "watcher", f"Watching '{lib['name']}': {st.found} existing files left alone")

    def _rescan_seconds(self) -> float:
        r = self.db.one("SELECT value FROM settings WHERE key='watch_rescan_minutes'")
        try:
            minutes = int(r["value"]) if r else DEFAULT_RESCAN_MINUTES
        except (ValueError, TypeError):
            minutes = DEFAULT_RESCAN_MINUTES
        return 60.0 * (minutes if 1 <= minutes <= 1440 else DEFAULT_RESCAN_MINUTES)

    def _settle(self, lib: dict, path: str, p: _Pending) -> bool:
        """Return True when the file needs no more attention."""
        try:
            st = os.stat(path)
        except OSError:
            # Gone, or the share is away: forget the file only if its library is reachable.
            return os.path.isdir(lib["root_path"])
        if (st.st_size, st.st_mtime_ns) != (p.size, p.mtime_ns):
            p.size, p.mtime_ns, p.since = st.st_size, st.st_mtime_ns, self._clock()
            return False
        if self._clock() - p.since < lib["settle_seconds"]:
            return False
        if not st.st_size:
            return True
        media = self.db.one("SELECT * FROM media_files WHERE path=?" +
                            (" COLLATE NOCASE" if os.name == "nt" else ""), (path,))
        if media and media["status"] in jobs.ACTIVE:
            return False  # a job is using it; look again when that ends
        known = media and (media["size_bytes"], media["mtime_ns"]) == (st.st_size, st.st_mtime_ns)
        if known and not media["arrived"] and not p.announced:
            return True
        if not is_free(path):
            return False
        media = self.scanner.scan_file(lib, path)
        if media and (media["arrived"] or p.announced):
            self._arrived(lib, media)
        return True

    def _arrived(self, lib: dict, media: dict) -> None:
        self.db.execute("UPDATE media_files SET arrived=0 WHERE id=?", (media["id"],))
        name = os.path.basename(media["path"])
        if converted.describe(media, converted.suffix(self.db)):
            return  # made by this app
        status = media["status"].replace("_", " ")
        if not lib["auto_optimize"]:
            self.db.event("info", "watcher", f"New file: {name} ({status})")
        elif media["status"] != "eligible":
            self.db.event("info", "watcher", f"New file not queued: {name} ({status})")
        elif jobs.enqueue(self.db, [media["id"]])["added"]:
            self.db.event("info", "watcher", f"New file queued: {name}")
