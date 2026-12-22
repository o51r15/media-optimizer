"""Bring the settings and history of a copy run by hand into the one installed app.

Until 2026-12-16 the installed program could also be started as "Media Optimizer (my account)", with its own
settings in ``%LOCALAPPDATA%\\MediaOptimizer``. The installed app now keeps everything in one folder, whichever way
it runs. ``bring_in`` moves the older data there. No copy of the app may be running.

Nothing is thrown away: both databases are saved first, and the old one stays in its folder under another name.
A run that was cut off can simply be repeated: the database is put in place last.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
import uuid
from pathlib import Path

from . import folders, jobs
from .config import APP_NAME, Settings
from .db import Database
from .replace import sha256_file

DB = "mediaopt.db"
NOTICE = "moved_in"  # setting: what happened, shown once in the app
_PATHS = (("libraries", "root_path"), ("libraries", "temp_path"), ("libraries", "recovery_path"),
          ("media_files", "path"), ("jobs", "output_path"), ("subtitles", "path"), ("subtitles", "work_path"),
          ("subtitles", "output_path"), ("arr_items", "path"))


def _save(source: Path, target: Path) -> None:
    """Copy a database, including what is still in its log file, without changing it."""
    a, b = sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True), sqlite3.connect(target)
    try:
        a.backup(b)
    finally:
        a.close()
        b.close()


def _new_path(path: str | None, old: str, new: str) -> str | None:
    """``path`` with the folder or drive ``old`` replaced, or None if it is not inside."""
    old = old.rstrip("\\/")
    if path and path[:len(old)].lower() == old.lower() and (len(path) == len(old) or path[len(old)] in "\\/"):
        return new.rstrip("\\/") + path[len(old):]
    return None


def replace_paths(db: Database, old: str, new: str) -> int:
    """Change every stored path inside ``old``. A path that is already stored under its new name is left alone."""
    changed = 0
    with db.tx() as c:
        for table, column in _PATHS:
            rows = c.execute(f"SELECT rowid AS r, {column} AS p FROM {table} WHERE {column} IS NOT NULL").fetchall()
            for r in rows:
                if p := _new_path(r["p"], old, new):
                    changed += c.execute(f"UPDATE OR IGNORE {table} SET {column}=? WHERE rowid=?", (p, r["r"])).rowcount
        for r in c.execute("SELECT key, value FROM settings WHERE key LIKE 'integration%'").fetchall():
            value = json.loads(r["value"])
            for m in value.get("mappings", []) if isinstance(value, dict) else []:
                m["local"] = _new_path(m.get("local"), old, new) or m.get("local")
            c.execute("UPDATE settings SET value=? WHERE key=?", (json.dumps(value), r["key"]))
    return changed


def use_network_paths(db: Database, drives: dict[str, str]) -> int:
    """Replace drive letters such as M: by the network address, because the service cannot see the letters."""
    return sum(replace_paths(db, f"{letter}:", share) for letter, share in drives.items())


def _is_empty(db: Database) -> bool:
    return not db.one("SELECT 1 FROM libraries") and not db.one("SELECT 1 FROM jobs")


def _last_used(db: Database) -> str:
    return db.one("SELECT MAX(t) AS t FROM (SELECT MAX(created_at) AS t FROM jobs UNION ALL "
                  "SELECT MAX(scanned_at) FROM media_files UNION ALL SELECT MAX(created_at) FROM libraries)")["t"] or ""


def _insert(c: sqlite3.Connection, table: str, row: dict, **changes) -> int | None:
    """Add a row under a new id. None if an equal one is there."""
    row = {k: v for k, v in {**row, **changes}.items() if k != "id" or table == "jobs"}
    cur = c.execute(f"INSERT OR IGNORE INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                    list(row.values()))
    return cur.lastrowid if cur.rowcount else None


def merge(into: Database, other: Database, drives: dict[str, str]) -> dict:
    """Add what ``other`` has and ``into`` does not. Where both know something, ``into`` is kept."""
    def key(path: str) -> str:
        return os.path.normcase(folders.network_path(path, drives))

    def overlap(a: str, b: str) -> bool:
        a, b = a.rstrip("\\") + "\\", b.rstrip("\\") + "\\"
        return a.startswith(b) or b.startswith(a)
    count = {"libraries": 0, "videos": 0, "conversions": 0}
    with into.tx() as c:
        def rows(sql: str) -> list[dict]:
            return [dict(r) for r in c.execute(sql).fetchall()]
        for s in other.query("SELECT * FROM settings"):
            c.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?,?)", (s["key"], s["value"]))
        for item in other.query("SELECT * FROM arr_items"):
            _insert(c, "arr_items", item)
        names = {}
        for table, kind, column in (("profiles", "custom", "name"), ("once_settings", "once", "data")):
            for p in other.query(f"SELECT * FROM {table}"):
                same = c.execute(f"SELECT * FROM {table} WHERE {column}=?", (p[column],)).fetchone()
                if same and same["data"] != p["data"]:  # another profile with this name
                    p["name"], same = f"{p['name'][:45]} (my account)", None
                    p["data"] = json.dumps({**json.loads(p["data"]), "name": p["name"]})
                new = same["id"] if same else _insert(c, table, p)
                if new:
                    names[f"{kind}_{p['id']}"] = f"{kind}_{new}"

        def profile(name: str) -> str:
            base, at, codec = name.partition("@")
            return names.get(base, base) + at + codec

        roots = {key(x["root_path"]): x["id"] for x in rows("SELECT id, root_path FROM libraries")}
        libs = {}
        for lib in other.query("SELECT * FROM libraries"):
            k = key(lib["root_path"])
            if k not in roots and any(overlap(k, r) for r in roots):
                continue  # one library inside another is not allowed; its videos are found by path below
            if k not in roots:
                roots[k] = _insert(c, "libraries", lib, profile=profile(lib["profile"]))
                count["libraries"] += 1
            libs[lib["id"]] = roots[k]
        known = {key(m["path"]): m for m in rows("SELECT id, path, converted_at, converted_with FROM media_files")}
        media = {}
        for m in other.query("SELECT * FROM media_files"):
            mine = known.get(key(m["path"]))
            if mine:
                media[m["id"]] = mine["id"]
                if (m["converted_at"] or m["converted_with"]) and not (mine["converted_at"] or mine["converted_with"]):
                    c.execute("UPDATE media_files SET converted_at=?, converted_with=?, optimized_profile=?, status=? "
                              "WHERE id=?", (m["converted_at"], m["converted_with"] and profile(m["converted_with"]),
                                             m["optimized_profile"], m["status"], mine["id"]))
            elif m["library_id"] in libs:
                new = _insert(c, "media_files", m, library_id=libs[m["library_id"]],
                              converted_with=m["converted_with"] and profile(m["converted_with"]))
                if new:
                    media[m["id"]] = new
                    count["videos"] += 1
        for j in other.query("SELECT * FROM jobs ORDER BY id"):
            if j["media_id"] not in media:
                continue
            same = c.execute("SELECT 1 FROM jobs WHERE media_id=? AND created_at=? AND finished_at IS ? "
                             "AND status=? AND replacement_state IS ? AND verified_sha256 IS ?",
                             (media[j["media_id"]], j["created_at"], j["finished_at"], j["status"],
                              j["replacement_state"], j["verified_sha256"])).fetchone()
            if j["status"] in jobs.ACTIVE or j["replacement_state"] in ("pending", "deferred"):
                # Do not let either installation publish first after merging two unfinished jobs.
                same = False
                mid = media[j["media_id"]]
                conflict = ("media_id=? AND (status IN "
                            "('queued','preparing','converting','verifying','review_required','replacing') "
                            "OR replacement_state IN ('pending','deferred'))")
                if c.execute("SELECT 1 FROM jobs WHERE " + conflict, (mid,)).fetchone():
                    message = "Overlapping conversions on upgrade. Inspect both outputs and backups."
                    c.execute("UPDATE jobs SET status='failed', replacement_state='deferred', message=?, "
                              "finished_at=datetime('now') WHERE " + conflict, (message, mid))
                    c.execute("UPDATE media_files SET status='failed' WHERE id=?", (mid,))
                    j = dict(j, status="failed", replacement_state="deferred", message=message,
                             finished_at=c.execute("SELECT datetime('now')").fetchone()[0])
            if not same and _insert(c, "jobs", j, media_id=media[j["media_id"]],
                                    profile=profile(j["profile"])):
                count["conversions"] += 1
                if j["status"] in jobs.ACTIVE:
                    c.execute("UPDATE media_files SET status=? WHERE id=?", (j["status"], media[j["media_id"]]))
        for s in other.query("SELECT * FROM subtitles"):
            if s["media_id"] in media:
                _insert(c, "subtitles", s, media_id=media[s["media_id"]])
    return count


def _copy_helpers(old: Path, main: Path, a: Database) -> list[tuple[str, str]]:
    """An imported work file must never alias an existing job or future job-N output."""
    paths = []
    for top in ("work", "cache"):
        src, dst = old / top, main / top
        if dst.exists() or (main / DB).exists() and any(src.glob("job-*")):
            dst = dst / ("import-" + uuid.uuid4().hex)
        paths.append((str(src), str(dst)))
        for f in src.rglob("*"):
            if f.is_file():
                target = dst / f.relative_to(src)
                target.parent.mkdir(parents=True, exist_ok=True)
                with f.open("rb") as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output, 1024 * 1024)
                if sha256_file(str(f)) != sha256_file(str(target)):
                    raise OSError(f"could not verify imported file {target}")
    paths.append((str(old), str(main)))
    for src, dst in paths:
        replace_paths(a, src, dst)
    return paths


def _journals(old: Path, main: Path, paths: list[tuple[str, str]], offset: int, db: Database) -> list[dict]:
    records = []
    for f in sorted((old / "journal").glob("*.json")):
        record = json.loads(f.read_text(encoding="utf-8"))
        if record["id"] != f.stem:
            raise ValueError(f"unrecognised journal {f.name}")
        if (main / "journal" / f.name).exists():
            record["id"] = uuid.uuid4().hex
        if record["job_id"]:
            record["job_id"] += offset
            if not db.one("SELECT 1 FROM jobs WHERE id=?", (record["job_id"],)):
                raise ValueError(f"unmatched conversion in journal {f.name}")
        for k, v in record.items():
            if isinstance(v, str):
                for src, dst in paths:
                    if changed := _new_path(v, src, dst):
                        record[k] = changed
                        break
        records.append(record)
    return records


def _finish_import(old: Path, main: Path) -> str | None:
    """After the database swap, replay the exact journal map even if setup was interrupted."""
    if not (main / DB).is_file():
        return None
    conn = sqlite3.connect(main / DB, isolation_level=None)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='pending_import'").fetchone():
            return None
        folder, stamp, records, text = conn.execute("SELECT * FROM pending_import").fetchone()
        if Path(folder) != old:
            raise RuntimeError("finish the previous account migration first")
        for data in json.loads(records):
            target = main / "journal" / (data["id"] + ".json")
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                if json.loads(target.read_text(encoding="utf-8")) != data:
                    raise FileExistsError(target)
                continue
            tmp = target.with_suffix(".importing")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, target)
        for end in ("-wal", "-shm", ""):
            if (f := old / f"{DB}{end}").exists():
                f.rename(old / f"mediaopt-moved-{stamp}.db{end}")
        conn.execute("DROP TABLE pending_import")
        return text
    finally:
        conn.close()


def bring_in_mine(settings: Settings) -> str | None:
    """For the installed program, started by the person whose copy it is."""
    local = os.environ.get("LOCALAPPDATA")
    return bring_in(Path(local) / APP_NAME, settings.data_dir, folders.my_drives()) if local else None


def bring_in(old: Path, main: Path, drives: dict[str, str] | None = None) -> str | None:
    """Returns what happened, in words for the user, or None if there was nothing to do."""
    source = old / DB
    if old.resolve() == main.resolve():
        return None
    resumed = _finish_import(old, main)
    if resumed or not source.is_file():
        return resumed
    (main / "backups").mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    mine, theirs = main / "backups" / f"my-account-{stamp}.db", main / "backups" / f"service-{stamp}.db"
    _save(source, mine)
    had_main = (main / DB).is_file()
    if had_main:
        _save(main / DB, theirs)

    build = [main / f"moving-{n}.db" for n in ("a", "b")]
    for f in build:
        for end in ("", "-wal", "-shm"):
            Path(f"{f}{end}").unlink(missing_ok=True)
    shutil.copy2(mine, build[0])
    a = Database(build[0])
    b = None
    result = a
    try:
        paths = _copy_helpers(old, main, a)
        offset = 0
        if had_main:
            shutil.copy2(theirs, build[1])
            b = Database(build[1])
            # Preserve the service's IDs regardless of which settings win. Shift
            # imported IDs above its entire range, including in unfinished journals.
            offset = b.one("SELECT COALESCE(MAX(id),0) n FROM jobs")["n"]
            if offset:
                with a.tx() as c:
                    c.execute("UPDATE jobs SET id=-id")
                    c.execute("UPDATE jobs SET id=?-id", (offset,))
        if _is_empty(a) and b and not _is_empty(b):
            result, text = b, "The copy you started by hand had no libraries, so the settings of the background " \
                              "service are used."
        elif not b or _is_empty(b):
            text = "Your libraries, settings and history from \"Media Optimizer (my account)\" are now used here."
        else:
            result, other = (a, b) if _last_used(a) >= _last_used(b) else (b, a)
            n = merge(result, other, drives or {})
            text = "\"Media Optimizer (my account)\" and the background service are now one app. The settings of the " \
                   f"{'copy you started by hand' if result is a else 'background service'} were used last, so they " \
                   f"are kept. Added from the other: libraries: {n['libraries']}, videos: {n['videos']}, " \
                   f"conversions in the history: {n['conversions']}."
        text += f" Copies of the earlier data are in {main / 'backups'}."
        result.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?,?)", (NOTICE, json.dumps(text)))
        result.event("info", "system", text)
        records = _journals(old, main, paths, offset, result)
        result.execute("CREATE TABLE pending_import (folder TEXT, stamp TEXT, journals TEXT, notice TEXT)")
        result.execute("INSERT INTO pending_import VALUES (?,?,?,?)", (str(old), stamp, json.dumps(records), text))
        result.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        a.close()
        if b:
            b.close()
    for end in ("-wal", "-shm"):
        (main / f"{DB}{end}").unlink(missing_ok=True)  # it belongs to the database that is replaced
    os.replace(result.path, main / DB)
    for f in build:
        for end in ("", "-wal", "-shm"):
            Path(f"{f}{end}").unlink(missing_ok=True)
    return _finish_import(old, main)
