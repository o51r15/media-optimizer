"""SQLite persistence with forward-only, versioned migrations.

SQLite is used in WAL mode so the API can read while workers write. Each
migration runs once and is recorded in ``schema_version``; upgrades therefore
preserve existing data (spec §27).
"""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

MIGRATIONS: list[str] = [
    # 1: initial schema
    """
    CREATE TABLE libraries (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('movies','tv','other')),
        root_path TEXT NOT NULL UNIQUE,
        temp_path TEXT,
        recovery_path TEXT,
        profile TEXT NOT NULL DEFAULT 'balanced',
        enabled INTEGER NOT NULL DEFAULT 1,
        watch INTEGER NOT NULL DEFAULT 0,
        min_size_bytes INTEGER NOT NULL DEFAULT 0,
        min_savings_pct REAL NOT NULL DEFAULT 20,
        protection_mode TEXT NOT NULL DEFAULT 'manual_approval',
        hardware TEXT NOT NULL DEFAULT 'auto',
        ignore_patterns TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    );

    CREATE TABLE media_files (
        id INTEGER PRIMARY KEY,
        library_id INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
        path TEXT NOT NULL UNIQUE,
        rel_path TEXT NOT NULL,
        size_bytes INTEGER NOT NULL,
        mtime_ns INTEGER NOT NULL,
        inode TEXT,
        nlink INTEGER NOT NULL DEFAULT 1,
        title TEXT,
        year INTEGER,
        series TEXT,
        season INTEGER,
        episode INTEGER,
        container TEXT,
        duration_s REAL,
        bitrate INTEGER,
        video_codec TEXT,
        width INTEGER,
        height INTEGER,
        resolution TEXT,
        fps REAL,
        bit_depth INTEGER,
        pix_fmt TEXT,
        hdr TEXT,
        audio_codecs TEXT,
        audio_count INTEGER,
        subtitle_count INTEGER,
        chapter_count INTEGER,
        probe_json TEXT,
        probe_error TEXT,
        est_size_bytes INTEGER,
        status TEXT NOT NULL DEFAULT 'discovered',
        optimized_profile TEXT,
        missing INTEGER NOT NULL DEFAULT 0,
        scanned_at TEXT,
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    CREATE INDEX ix_media_library ON media_files(library_id);
    CREATE INDEX ix_media_size ON media_files(size_bytes);

    CREATE TABLE jobs (
        id INTEGER PRIMARY KEY,
        media_id INTEGER NOT NULL REFERENCES media_files(id) ON DELETE CASCADE,
        profile TEXT NOT NULL,
        status TEXT NOT NULL,
        priority INTEGER NOT NULL DEFAULT 0,
        position REAL NOT NULL,
        hardware TEXT NOT NULL DEFAULT 'cpu',
        progress REAL NOT NULL DEFAULT 0,
        fps REAL,
        eta_s INTEGER,
        source_size INTEGER,
        source_mtime_ns INTEGER,
        output_path TEXT,
        output_size INTEGER,
        engine_version TEXT,
        command TEXT,
        message TEXT,
        log TEXT NOT NULL DEFAULT '',
        attempts INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        started_at TEXT,
        finished_at TEXT
    );
    -- Duplicate prevention: at most one live job per media file.
    CREATE UNIQUE INDEX ux_jobs_active ON jobs(media_id)
        WHERE status IN ('queued','preparing','converting','verifying','review_required','replacing');

    CREATE TABLE events (
        id INTEGER PRIMARY KEY,
        ts TEXT NOT NULL DEFAULT (datetime('now')),
        level TEXT NOT NULL,
        source TEXT NOT NULL,
        message TEXT NOT NULL
    );

    CREATE TABLE settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
    # 2: subtitles (sidecar files and embedded tracks) and their sync results
    """
    CREATE TABLE subtitles (
        id INTEGER PRIMARY KEY,
        media_id INTEGER NOT NULL REFERENCES media_files(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK (kind IN ('sidecar','embedded')),
        path TEXT,
        stream_index INTEGER,
        language TEXT,
        forced INTEGER NOT NULL DEFAULT 0,
        codec TEXT NOT NULL,
        title TEXT,
        is_text INTEGER NOT NULL,
        size_bytes INTEGER,
        mtime_ns INTEGER,
        status TEXT NOT NULL DEFAULT 'found',
        offset_s REAL,
        scale REAL,
        score REAL,
        cue_count INTEGER,
        preview TEXT,
        work_path TEXT,
        output_path TEXT,
        engine_version TEXT,
        message TEXT,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    CREATE UNIQUE INDEX ux_subtitles_path ON subtitles(media_id, path) WHERE kind='sidecar';
    CREATE UNIQUE INDEX ux_subtitles_stream ON subtitles(media_id, stream_index) WHERE kind='embedded';
    CREATE INDEX ix_subtitles_status ON subtitles(status);
    """,
    # 3: add synced copies of late or early subtitles while converting
    """
    ALTER TABLE libraries ADD COLUMN add_synced_subtitles INTEGER NOT NULL DEFAULT 1;
    """,
    # 4: download missing subtitles (off until an account is set up)
    """
    ALTER TABLE libraries ADD COLUMN download_subtitles INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE libraries ADD COLUMN subtitle_languages TEXT NOT NULL DEFAULT '["eng"]';
    ALTER TABLE libraries ADD COLUMN allow_hearing_impaired INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE subtitles ADD COLUMN origin TEXT;
    """,
    # 5: watching for new files. watch_baseline: the files already there have been recorded.
    """
    ALTER TABLE libraries ADD COLUMN auto_optimize INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE libraries ADD COLUMN settle_seconds INTEGER NOT NULL DEFAULT 120;
    ALTER TABLE libraries ADD COLUMN watch_baseline INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE media_files ADD COLUMN arrived INTEGER NOT NULL DEFAULT 0;
    """,
    # 6: titles and episode numbers from Radarr and Sonarr (see metadata.py)
    """
    CREATE TABLE arr_items (
        app TEXT NOT NULL,
        path TEXT NOT NULL,
        remote_id INTEGER NOT NULL,
        title TEXT,
        year INTEGER,
        series TEXT,
        season INTEGER,
        episode INTEGER,
        PRIMARY KEY (path, app)
    );
    """,
    # 7: profiles made by the user; "data" is checked by custom_profiles.ProfileIn
    """
    CREATE TABLE profiles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        data TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    # 8: which files are already converted (see converted.py). Dry runs convert nothing.
    """
    ALTER TABLE media_files ADD COLUMN converted_at TEXT;
    ALTER TABLE media_files ADD COLUMN converted_with TEXT;
    ALTER TABLE media_files ADD COLUMN converted_copy INTEGER NOT NULL DEFAULT 0;
    UPDATE media_files SET (converted_at, converted_with) =
        (SELECT date(j.finished_at), j.profile FROM jobs j WHERE j.media_id=media_files.id AND j.status='completed'
         AND (j.message LIKE 'replaced%' OR j.message LIKE 'saved alongside%') ORDER BY j.id DESC LIMIT 1)
        WHERE status='completed';
    """,
    # 9: the subtitle check chosen for one conversion; NULL follows the settings of the library
    """
    ALTER TABLE jobs ADD COLUMN check_subtitles INTEGER;
    """,
    # 10: subtitles the user asked for (request: the candidates to try; embed: also add it when converting), and
    # which existing subtitle tracks a converted file keeps (jobs: JSON, NULL follows the library)
    """
    ALTER TABLE subtitles ADD COLUMN request TEXT;
    ALTER TABLE subtitles ADD COLUMN embed INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE jobs ADD COLUMN subtitle_tracks TEXT;
    ALTER TABLE libraries ADD COLUMN subtitle_tracks TEXT NOT NULL DEFAULT 'keep';
    """,
    # 11: settings made for one conversion on the Convert screen. Jobs refer to them as profile "once_<id>".
    """
    CREATE TABLE once_settings (id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL UNIQUE);
    """,
    # 12: when each step of a conversion began and ended: JSON [[name, start, end or null], ...] in Unix time
    """
    ALTER TABLE jobs ADD COLUMN steps TEXT;
    """,
    # 13: bind approvals to verified bytes and record actual replacement outcomes.
    """
    ALTER TABLE jobs ADD COLUMN verified_sha256 TEXT;
    ALTER TABLE jobs ADD COLUMN replacement_state TEXT;
    ALTER TABLE jobs ADD COLUMN recovered_bytes INTEGER;
    """,
]


KEEP_BACKUPS = 5


class NewerDatabase(RuntimeError):
    pass


class Database:
    """Thin thread-safe wrapper around a single SQLite connection."""

    def __init__(self, path: Path | str):
        self.path = str(path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if self.path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self.migrate()

    def migrate(self) -> int:
        with self._lock:
            self._conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
            row = self._conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
            current = row["v"] or 0
            if current > len(MIGRATIONS):
                raise NewerDatabase("the settings were saved by a newer version of the app; install that version again")
            if 0 < current < len(MIGRATIONS):
                self._backup(current)
            for i, sql in enumerate(MIGRATIONS[current:], start=current + 1):
                self._conn.execute("BEGIN")
                try:
                    for stmt in _split_sql(sql):
                        self._conn.execute(stmt)
                    self._conn.execute("INSERT INTO schema_version(version) VALUES (?)", (i,))
                    self._conn.execute("COMMIT")
                except Exception:
                    self._conn.execute("ROLLBACK")
                    raise
            return len(MIGRATIONS)

    def _backup(self, version: int) -> None:
        """Copy the database before changing its structure. An upgrade does not start without it."""
        if self.path == ":memory:":
            return
        folder = Path(self.path).parent / "backups"
        folder.mkdir(exist_ok=True)
        stem = Path(self.path).stem
        target = sqlite3.connect(folder / f"{stem}-v{version}-{time.strftime('%Y%m%d-%H%M%S')}.db")
        try:
            self._conn.backup(target)
        finally:
            target.close()
        for old in sorted(folder.glob(f"{stem}-v*.db"), key=lambda f: f.stat().st_mtime)[:-KEEP_BACKUPS]:
            old.unlink(missing_ok=True)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def query(self, sql: str, params: Any = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: Any = ()) -> dict | None:
        with self._lock:
            r = self._conn.execute(sql, params).fetchone()
            return dict(r) if r else None

    def event(self, level: str, source: str, message: str) -> None:
        self.execute(
            "INSERT INTO events(level, source, message) VALUES (?,?,?)", (level, source, message)
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _split_sql(script: str) -> list[str]:
    """Split a migration script into statements (no semicolons inside our DDL strings)."""
    out, buf = [], []
    for line in script.splitlines():
        if line.strip().startswith("--"):
            continue
        buf.append(line)
        if line.rstrip().endswith(";"):
            stmt = "\n".join(buf).strip()
            if stmt:
                out.append(stmt)
            buf = []
    tail = "\n".join(buf).strip()
    if tail:
        out.append(tail)
    return out
