"""Library scanner: walk authorised folders, cache FFprobe results, apply rules.

Unchanged files (same size and modification time) are never re-probed.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from dataclasses import asdict, dataclass, field

from . import converted, jobs, metadata, naming, pathmap, paths, profiles, rules, subtitles
from .db import Database
from .engines import ffprobe

_PATH_LOOKUP = "path=? COLLATE NOCASE" if os.name == "nt" else "path=?"

# Statuses owned by the job pipeline; the scanner must not overwrite them.
# Rule outcomes use "needs_review"; "review_required" is the job awaiting approval.
PIPELINE_STATUSES = {"queued", "preparing", "converting", "verifying", "review_required",
                     "replacing", "completed"}


@dataclass
class ScanState:
    library_id: int
    running: bool = True
    paused: bool = False
    found: int = 0
    probed: int = 0
    cached: int = 0
    skipped_unstable: int = 0
    errors: int = 0
    complete: bool = False  # reached the end without being cancelled
    current: str | None = None
    started: float = field(default_factory=time.time)
    finished: float | None = None


class Scanner:
    def __init__(self, db: Database, ffprobe_path: str | None = None, stable_seconds: int = 60):
        self.db = db
        self.ffprobe_path = ffprobe_path
        self.stable_seconds = stable_seconds
        self.states: dict[int, ScanState] = {}
        self._pause: dict[int, threading.Event] = {}
        self._cancel: dict[int, threading.Event] = {}
        self._lock = threading.Lock()
        self.processing: set[int] = set()
        self._listing = threading.local()  # last folder listed by each scan thread

    # ---- control -------------------------------------------------------
    def start(self, library_id: int) -> bool:
        with self._lock:
            st = self.states.get(library_id)
            if st and st.running:
                return False
            self.states[library_id] = ScanState(library_id)
            self._pause[library_id] = threading.Event()
            self._cancel[library_id] = threading.Event()
        threading.Thread(target=self.scan, args=(library_id,), kwargs={"reserved": True}, daemon=True,
                         name=f"scan-{library_id}").start()
        return True

    def pause(self, library_id: int, paused: bool) -> None:
        ev = self._pause.get(library_id)
        if ev:
            ev.set() if paused else ev.clear()
            self.states[library_id].paused = paused

    def cancel(self, library_id: int) -> None:
        ev = self._cancel.get(library_id)
        if ev:
            ev.set()

    def status(self) -> list[dict]:
        return [asdict(s) for s in self.states.values()]

    # ---- work ----------------------------------------------------------
    def scan(self, library_id: int, quiet: bool = False, include_recent: bool = False,
             reserved: bool = False) -> ScanState:
        """``quiet`` leaves uneventful results out of the event log. ``include_recent`` also records
        files that changed a moment ago and may not be complete."""
        with self._lock:
            if not reserved:
                if library_id in self.states and self.states[library_id].running:
                    return self.states[library_id]
                self._pause[library_id] = threading.Event()
                self._cancel[library_id] = threading.Event()
            st = self.states[library_id] = ScanState(library_id)
            lib = self.db.one("SELECT * FROM libraries WHERE id=?", (library_id,))
        self._listing.folder = None
        pause = self._pause.setdefault(library_id, threading.Event())
        cancel = self._cancel.setdefault(library_id, threading.Event())
        try:
            if not lib:
                raise ValueError(f"library {library_id} not found")
            root = lib["root_path"]
            if not os.path.isdir(root):
                self.db.event("error", "scanner", f"Library '{lib['name']}' folder is not reachable: {root}")
                return st
            ignore = json.loads(lib["ignore_patterns"] or "[]")
            profile = profiles.get(lib["profile"], self.db)
            seen: set[str] = set()
            for path in self._walk(root, ignore, _own_folders(lib)):
                while pause.is_set() and not cancel.is_set():
                    time.sleep(0.5)
                if cancel.is_set():
                    break
                st.current = path
                st.found += 1
                seen.add(path)
                try:
                    self._process(lib, profile, path, st, settled=include_recent)
                except Exception as e:  # never let one file stop the scan
                    st.errors += 1
                    self.db.event("warning", "scanner", f"{path}: {e}")
            if not cancel.is_set():
                self._mark_missing(library_id, seen)
                st.complete = True
            if quiet and not st.probed and not st.errors:
                return st
            self.db.event("info", "scanner",
                          f"Scan of '{lib['name']}' finished: {st.found} files, {st.probed} analysed, "
                          f"{st.cached} unchanged, {st.errors} errors")
        finally:
            st.running = False
            st.current = None
            st.finished = time.time()
        return st

    def scan_file(self, lib: dict, path: str) -> dict | None:
        """Analyse one finished file that just arrived. Returns its row, or None if the library excludes it."""
        path = pathmap.under_root(path, lib["root_path"])
        if not path:
            return None
        with self._lock:
            if lib["id"] in self.processing or not self.db.one("SELECT id FROM libraries WHERE id=?", (lib["id"],)):
                return None
            self.processing.add(lib["id"])
        try:
            return self._arrival(lib, path)
        finally:
            with self._lock:
                self.processing.discard(lib["id"])

    def _arrival(self, lib, path):
        rel = os.path.relpath(path, lib["root_path"])
        folders = [p.lower() for p in os.path.dirname(rel).replace("\\", "/").split("/") if p]
        if not paths.is_within(path, lib["root_path"]) \
                or any(p.startswith(".") or p in paths.DEFAULT_IGNORED_DIRS for p in folders) \
                or any(paths.is_within(path, own) for own in _own_folders(lib)) \
                or os.path.normcase(path) in jobs.pending_outputs(self.db) \
                or paths.matches_ignore(rel, json.loads(lib["ignore_patterns"] or "[]")):
            return None
        self._listing.folder = None
        # Analyse again if it was last read while still being copied.
        self.db.execute("UPDATE media_files SET mtime_ns=-1 WHERE " + _PATH_LOOKUP +
                        " AND probe_error IS NOT NULL", (path,))
        profile = profiles.get(lib["profile"], self.db)
        self._process(lib, profile, path, ScanState(lib["id"]), arrived=True, settled=True)
        return self.db.one("SELECT * FROM media_files WHERE " + _PATH_LOOKUP, (path,))

    def _walk(self, root: str, ignore: list[str], own_folders: list[str]):
        root_real = paths.resolve(root)
        skip = {os.path.normcase(os.path.abspath(p)) for p in own_folders}
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=lambda e: None):
            dirnames[:] = [d for d in dirnames
                           if d.lower() not in paths.DEFAULT_IGNORED_DIRS and not d.startswith(".")
                           and os.path.normcase(os.path.abspath(os.path.join(dirpath, d))) not in skip]
            pending = jobs.pending_outputs(self.db) if filenames else set()
            for fn in filenames:
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, root)
                if not paths.is_video(fn) or paths.looks_incomplete(fn) or fn.startswith("."):
                    continue
                if os.path.normcase(full) in pending:
                    continue
                if paths.matches_ignore(rel, ignore):
                    continue
                # Links that resolve outside the library are never followed.
                if not paths.is_within(full, root_real):
                    continue
                yield full

    def _process(self, lib: dict, profile: dict, path: str, st: ScanState, arrived: bool | None = None,
                 settled: bool = False) -> None:
        """``arrived``: whether a new or changed file counts as a new arrival (default: if the library is watched)."""
        stat = os.stat(path)
        if arrived is None:
            arrived = bool(lib["watch"] and lib["watch_baseline"])
        if not settled and time.time() - stat.st_mtime < self.stable_seconds:
            st.skipped_unstable += 1  # still being written/imported; next scan picks it up
            return
        rel = os.path.relpath(path, lib["root_path"])
        existing = self.db.one("SELECT * FROM media_files WHERE " + _PATH_LOOKUP, (path,))
        inode = f"{stat.st_dev}:{stat.st_ino}"
        if existing and existing["size_bytes"] == stat.st_size and existing["mtime_ns"] == stat.st_mtime_ns \
                and (existing["probe_json"] or existing["probe_error"]):
            st.cached += 1
            self.db.execute("UPDATE media_files SET missing=0, nlink=?, inode=? WHERE id=?",
                            (stat.st_nlink, inode, existing["id"]))
            self._note_copy(existing["id"], path)
            if existing["status"] not in PIPELINE_STATUSES:
                self._apply_rules(existing["id"], lib, profile)
            subtitles.discover(self.db, existing["id"], path, self._names_beside(path))
            return

        parsed = naming.parse(rel, lib["kind"])
        row = {
            "library_id": lib["id"], "path": path, "rel_path": rel, "size_bytes": stat.st_size,
            "mtime_ns": stat.st_mtime_ns, "inode": inode, "nlink": stat.st_nlink,
            "title": parsed.title, "year": parsed.year, "series": parsed.series,
            "season": parsed.season, "episode": parsed.episode, "probe_error": None,
            "probe_json": None, "converted_at": None, "converted_with": None,
        }
        row.update(metadata.lookup(self.db, path))
        if arrived:
            row["arrived"] = 1
        if existing and existing["status"] == "completed":
            row["status"] = "discovered"  # another file took its place, e.g. an upgrade: judge it afresh
        try:
            info, raw = ffprobe.probe(path, self.ffprobe_path)
            row.update({
                "container": info.container, "duration_s": info.duration_s, "bitrate": info.bitrate,
                "video_codec": info.video_codec, "width": info.width, "height": info.height,
                "resolution": info.resolution, "fps": info.fps, "bit_depth": info.bit_depth,
                "pix_fmt": info.pix_fmt, "hdr": info.hdr,
                "audio_codecs": ",".join(a.codec for a in info.audio),
                "audio_count": len(info.audio), "subtitle_count": len(info.subtitles),
                "chapter_count": info.chapter_count,
                "probe_json": json.dumps(info.to_dict()),
            })
            if info.converted:
                row["converted_at"], row["converted_with"] = info.converted
            st.probed += 1
        except ffprobe.ProbeError as e:
            row["probe_error"] = str(e)
            st.errors += 1

        cols = list(row)
        with self.db.tx():
            if not existing:
                existing = self.db.one("SELECT id FROM media_files WHERE " + _PATH_LOOKUP, (path,))
            media_id = self._save(existing, cols, row)
        self._note_copy(media_id, path)
        self._apply_rules(media_id, lib, profile)
        subtitles.discover(self.db, media_id, path, self._names_beside(path))

    def _save(self, existing, cols, row):
        if existing:
            sets = ", ".join(f"{c}=?" for c in cols)
            self.db.execute(
                f"UPDATE media_files SET {sets}, missing=0, optimized_profile=NULL, "
                f"scanned_at=datetime('now'), updated_at=datetime('now') WHERE id=?",
                [row[c] for c in cols] + [existing["id"]],
            )
            media_id = existing["id"]
        else:
            cur = self.db.execute(
                f"INSERT INTO media_files ({', '.join(cols)}, scanned_at) "
                f"VALUES ({', '.join('?' for _ in cols)}, datetime('now'))",
                [row[c] for c in cols],
            )
            media_id = cur.lastrowid
        return media_id

    def _names_beside(self, path: str) -> list[str]:
        folder = os.path.dirname(path)
        if getattr(self._listing, "folder", None) != folder:
            pending = jobs.pending_outputs(self.db)
            self._listing.names = [n for n in os.listdir(folder)
                                   if os.path.normcase(os.path.join(folder, n)) not in pending]
            self._listing.folder = folder
        return self._listing.names

    def _note_copy(self, media_id: int, path: str) -> None:
        found = converted.copy_beside(path, self._names_beside(path), converted.suffix(self.db), paths.is_video)
        self.db.execute("UPDATE media_files SET converted_copy=? WHERE id=?", (int(found), media_id))

    def _apply_rules(self, media_id: int, lib: dict, profile: dict) -> None:
        media = self.db.one("SELECT * FROM media_files WHERE id=?", (media_id,))
        d = rules.evaluate(media, lib, profile, converted.suffix(self.db))
        self.db.execute(
            "UPDATE media_files SET status=?, est_size_bytes=? WHERE id=? AND status NOT IN "
            "('queued','preparing','converting','verifying','review_required','replacing','completed')",
            (d.status if d.status != "review_required" else "needs_review", d.est_size_bytes, media_id),
        )

    def reapply_rules(self, profile_key: str) -> None:
        """Judge known files again after their profile changed, without reading them."""
        profile = profiles.get(profile_key, self.db)
        for lib in self.db.query("SELECT * FROM libraries WHERE profile=?", (profile_key,)):
            for m in self.db.query("SELECT id FROM media_files WHERE library_id=? AND missing=0", (lib["id"],)):
                self._apply_rules(m["id"], lib, profile)

    def _mark_missing(self, library_id: int, seen: set[str]) -> None:
        rows = self.db.query("SELECT id, path FROM media_files WHERE library_id=? AND missing=0", (library_id,))
        gone = [r["id"] for r in rows if r["path"] not in seen and not os.path.exists(r["path"])]
        for mid in gone:
            self.db.execute("UPDATE media_files SET missing=1 WHERE id=?", (mid,))


def _own_folders(lib: dict) -> list[str]:
    """Folders this app writes to; they may be inside the library and are not media."""
    return [p for p in (lib["temp_path"], lib["recovery_path"]) if p]


def rescan_one(db: Database, path: str, ffprobe_path: str | None = None) -> None:
    """Re-analyse a single file after replacement (forces a probe)."""
    m = db.one("SELECT * FROM media_files WHERE " + _PATH_LOOKUP, (path,))
    if not m:
        return
    lib = db.one("SELECT * FROM libraries WHERE id=?", (m["library_id"],))
    s = Scanner(db, ffprobe_path, stable_seconds=0)
    st = ScanState(lib["id"])
    db.execute("UPDATE media_files SET mtime_ns=-1 WHERE id=?", (m["id"],))
    s._process(lib, profiles.get(lib["profile"], db), path, st, arrived=False)


def library_stats(db: Database, library_id: int | None = None) -> dict:
    if library_id is None:
        where, params = "WHERE missing=0", ()
    else:
        where, params = "WHERE missing=0 AND library_id=?", (library_id,)
    total = db.one(f"SELECT COUNT(*) n, COALESCE(SUM(size_bytes),0) s FROM media_files {where}", params)
    est = db.one(
        f"SELECT COALESCE(SUM(size_bytes - est_size_bytes),0) s, COUNT(*) n FROM media_files {where} "
        f"AND status='eligible' AND est_size_bytes IS NOT NULL", params)
    by_codec = db.query(f"SELECT COALESCE(video_codec,'unknown') k, COUNT(*) n, SUM(size_bytes) s "
                        f"FROM media_files {where} GROUP BY k ORDER BY s DESC", params)
    by_res = db.query(f"SELECT COALESCE(resolution,'unknown') k, COUNT(*) n, SUM(size_bytes) s "
                      f"FROM media_files {where} GROUP BY k ORDER BY s DESC", params)
    return {"files": total["n"], "bytes": total["s"], "eligible_files": est["n"],
            "estimated_recoverable_bytes": est["s"], "by_codec": by_codec, "by_resolution": by_res}


def disk_usage(path: str) -> dict | None:
    try:
        u = shutil.disk_usage(path)
        return {"total": u.total, "used": u.used, "free": u.free}
    except OSError:
        return None

