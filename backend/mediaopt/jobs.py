"""Persistent conversion queue (spec §11)."""

from __future__ import annotations

import json
import os
import sqlite3
import time

from . import converted, profiles, tracks
from .db import Database
from .subtitles import my_languages

ACTIVE = ("queued", "preparing", "converting", "verifying", "review_required", "replacing")
RUNNING = ("preparing", "converting", "verifying", "replacing")
FINAL = ("completed", "failed", "cancelled", "rejected")


class QueueError(ValueError):
    pass


def enqueue(db: Database, media_ids: list[int], profile: str | None = None, priority: int = 0,
            hardware: str | None = None, again: bool = True, codec: str | None = None,
            check_subtitles: bool | None = None, subtitle_tracks: dict | None = None) -> dict:
    """``codec``: convert to this video format instead of the profile's own.
    ``again``: also queue files that were already converted. Otherwise they are returned under ``converted``.
    ``check_subtitles``: compare and look for text subtitles while converting; None follows the library.
    ``subtitle_tracks``: which existing tracks to keep, see ``tracks.subtitle_choice``; None follows the library."""
    added, skipped, done = [], [], []
    ending, names = converted.suffix(db), profiles.names(db)
    pos = db.one("SELECT COALESCE(MAX(position),0) AS p FROM jobs")["p"]
    mine = my_languages(db)
    with db.tx():  # all at once: one write for a batch of thousands
        for mid in media_ids:
            m = db.one("SELECT m.*, l.profile AS lib_profile, l.hardware AS lib_hw, "
                       "l.subtitle_tracks AS lib_tracks FROM media_files m "
                       "JOIN libraries l ON l.id=m.library_id WHERE m.id=?", (mid,))
            if not m or m["missing"]:
                skipped.append({"media_id": mid, "reason": "not found"})
                continue
            if db.one("SELECT 1 FROM jobs WHERE media_id=? AND replacement_state IN ('deferred','pending')", (mid,)):
                skipped.append({"media_id": mid, "reason": "unresolved replacement; check the recovery log"})
                continue
            prof = profile or m["lib_profile"]
            if codec:
                prof = profiles.get(f"{prof.partition('@')[0]}@{codec}", db)["key"]
            if not profiles.get(prof, db).get("convert", True):
                skipped.append({"media_id": mid, "reason": "profile does not convert"})
                continue
            if not again and m["status"] not in ACTIVE and (was := converted.describe(m, ending)):
                was["with"] = names.get(was["with"], was["with"])
                done.append({"media_id": mid, "name": m["rel_path"], **was})
                continue
            pos += 1
            choice = None
            if subtitle_tracks:
                count = len((json.loads(m["probe_json"] or "null") or {}).get("subtitles") or [])
                choice = tracks.subtitle_choice(subtitle_tracks, m["lib_tracks"], mine, count)
                if subtitle_tracks["mode"] == "auto" and choice["mode"] == m["lib_tracks"]:
                    choice = None  # follows the library
            try:
                cur = db.execute(
                    "INSERT INTO jobs(media_id, profile, status, priority, position, hardware, source_size, "
                    "source_mtime_ns, check_subtitles, subtitle_tracks) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (mid, prof, "queued", priority, pos, hardware or m["lib_hw"], m["size_bytes"], m["mtime_ns"],
                     check_subtitles, json.dumps(choice) if choice else None),
                )
            except sqlite3.IntegrityError:
                skipped.append({"media_id": mid, "reason": "already queued"})
                continue
            db.execute("UPDATE media_files SET status='queued' WHERE id=?", (mid,))
            added.append(cur.lastrowid)
    return {"added": added, "skipped": skipped, "converted": done}


def list_jobs(db: Database, statuses: tuple[str, ...] | None = None, limit: int = 500) -> list[dict]:
    sql = ("SELECT j.id, j.media_id, j.profile, j.status, j.priority, j.position, j.hardware, j.progress, "
           "j.fps, j.eta_s, j.source_size, j.output_size, j.output_path, j.engine_version, j.message, j.attempts, "
           "j.verified_sha256 IS NOT NULL AS content_verified, j.replacement_state, j.steps, j.created_at, "
           "j.started_at, j.finished_at, m.path, m.title, m.series, m.season, m.episode, "
           "m.resolution, m.video_codec, "
           "(l.protection_mode='manual_approval' OR j.status='review_required') AS asks_first, "
           "COALESCE(j.check_subtitles, l.add_synced_subtitles OR l.download_subtitles) AS checks_subtitles "
           "FROM jobs j JOIN media_files m ON m.id=j.media_id JOIN libraries l ON l.id=m.library_id")
    params: list = []
    if statuses:
        sql += f" WHERE j.status IN ({','.join('?' * len(statuses))})"
        params += list(statuses)
    sql += " ORDER BY CASE WHEN j.status IN ('preparing','converting','verifying','replacing') THEN 0 ELSE 1 END, " \
           "j.priority DESC, j.position ASC LIMIT ?"
    params.append(limit)
    rows = db.query(sql, params)
    names = {k: profiles.name_of(k, db) for k in {r["profile"] for r in rows}}
    return [{**r, "content_verified": bool(r["content_verified"]), "profile_name": names[r["profile"]],
             "steps": step_times(r["steps"])} for r in rows]


def step_times(steps: str | None) -> list[dict]:
    """How long each step took or has taken so far. A step that came back, such as saving after the approval,
    is added up; waiting for the approval is no step and does not count."""
    out: dict[str, dict] = {}
    for name, start, end in json.loads(steps or "[]"):
        s = out.setdefault(name, {"name": name, "seconds": 0.0, "running": False})
        s["seconds"] = round(s["seconds"] + max(0.0, (end or time.time()) - start), 1)
        s["running"] = end is None
    return list(out.values())


def begin_step(db: Database, job_id: int, name: str | None) -> None:
    """Note that a step begins now, which ends the one before. None only ends it."""
    row = db.one("SELECT steps FROM jobs WHERE id=?", (job_id,))
    steps = json.loads(row["steps"] or "[]") if row else []
    now = round(time.time(), 1)
    if steps and steps[-1][2] is None:
        if steps[-1][0] == name:
            return
        steps[-1][2] = now
    elif name is None:
        return
    if name:
        steps.append([name, now, None])
    db.execute("UPDATE jobs SET steps=? WHERE id=?", (json.dumps(steps), job_id))


def pending_outputs(db: Database) -> set[str]:
    """Converted files that wait for approval beside their originals. They are not media yet."""
    return {os.path.normcase(r["output_path"]) for r in db.query(
        "SELECT output_path FROM jobs WHERE output_path IS NOT NULL AND status IN "
        f"({','.join('?' * len(ACTIVE))})", ACTIVE)}


def claim_next(db: Database, worker_type: str, worker_hw_ok) -> dict | None:
    """Atomically move the next queued job to 'preparing'."""
    with db.tx() as c:
        rows = c.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY priority DESC, position ASC").fetchall()
        for r in rows:
            if worker_hw_ok(dict(r)):
                c.execute("UPDATE jobs SET status='preparing', started_at=datetime('now'), attempts=attempts+1, "
                          "steps=NULL "
                          "WHERE id=?", (r["id"],))
                return dict(c.execute("SELECT * FROM jobs WHERE id=?", (r["id"],)).fetchone())
    return None


def set_status(db: Database, job_id: int, status: str, message: str | None = None, **fields) -> None:
    sets = ["status=?"]
    params: list = [status]
    if status not in RUNNING:
        begin_step(db, job_id, None)
    if status in ("review_required", "completed"):
        fields = {"progress": 100, "eta_s": None, **fields}
    if message is not None:
        sets.append("message=?")
        params.append(message)
    for k, v in fields.items():
        sets.append(f"{k}=?")
        params.append(v)
    if status in FINAL:
        sets.append("finished_at=datetime('now')")
    params.append(job_id)
    db.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id=?", params)
    media_status = {"rejected": "skipped", "cancelled": "eligible"}.get(status, status)
    db.execute("UPDATE media_files SET status=CASE WHEN ?='eligible' AND (converted_at IS NOT NULL OR converted_copy) "
               "THEN 'skipped' ELSE ? END WHERE id=(SELECT media_id FROM jobs WHERE id=?)",
               (media_status, media_status, job_id))


def append_log(db: Database, job_id: int, text: str, max_len: int = 200_000) -> None:
    db.execute("UPDATE jobs SET log = substr(log || ?, -?) WHERE id=?", (text, max_len, job_id))


def move(db: Database, job_id: int, before_job_id: int | None) -> None:
    """Reorder: place job before another (or at the end when None)."""
    with db.tx():
        def queued(key):
            item = db.one("SELECT priority, position FROM jobs WHERE id=? AND status='queued'", (key,))
            if not item:
                raise QueueError("the selected job is no longer queued")
            return item
        queued(job_id)
        if before_job_id == job_id:
            return
        if before_job_id is None:
            last = db.one("SELECT MIN(priority) AS priority, MAX(position)+1 AS p FROM jobs WHERE status='queued'")
            priority, pos = last["priority"], last["p"]
        else:
            target = queued(before_job_id)
            priority = target["priority"]
            prev = db.one("SELECT MAX(position) AS p FROM jobs WHERE status='queued' AND priority=? AND position < ?",
                          (priority, target["position"]))["p"]
            pos = ((prev if prev is not None else target["position"] - 1) + target["position"]) / 2
        db.execute("UPDATE jobs SET priority=?, position=? WHERE id=?", (priority, pos, job_id))


def retry(db: Database, job_id: int) -> None:
    j = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not j or j["status"] not in ("failed", "cancelled", "rejected"):
        raise QueueError("only failed, cancelled or rejected jobs can be retried")
    if profiles.name_of(j["profile"], db) == "deleted profile":
        raise QueueError("the profile of this job was deleted; add the video to the queue again")
    enq = enqueue(db, [j["media_id"]], j["profile"], j["priority"], j["hardware"],
                  check_subtitles=j["check_subtitles"],
                  subtitle_tracks=json.loads(j["subtitle_tracks"]) if j["subtitle_tracks"] else None)
    if not enq["added"]:
        raise QueueError(enq["skipped"][0]["reason"] if enq["skipped"] else "could not retry")


def recover_after_restart(db: Database) -> int:
    """Jobs interrupted mid-encode restart from the beginning (HandBrake cannot resume)."""
    rows = db.query("SELECT id FROM jobs WHERE status IN ('preparing','converting','verifying')")
    for r in rows:
        set_status(db, r["id"], "queued", "restarted after interruption (encoding restarts from the beginning)",
                   progress=0, fps=None, eta_s=None)
    return len(rows)
