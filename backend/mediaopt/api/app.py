"""HTTP API and static web UI.

The server only listens on loopback. See docs/SECURITY.md for local access limits.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
import re
import subprocess
import threading
from contextlib import asynccontextmanager, contextmanager, suppress
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, SecretStr

from .. import (
    __version__,
    batch,
    converted,
    custom_profiles,
    folders,
    jobs,
    movein,
    opener,
    pathmap,
    profiles,
    rules,
    scanner,
    secrets,
    suboverview,
    subtitles,
    sysload,
    updates,
    watcher,
)
from ..config import Settings
from ..db import Database
from ..engines import dynamic_hdr, ffmpeg, ffprobe, find_executable, handbrake, subsync, verify
from ..integrations import Integrations
from ..providers import opensubtitles
from ..providers.base import MAX_SUBTITLE_BYTES, UnusableFile
from ..providers.http import ServiceError
from ..providers.plexsubs import PlexSubtitles
from ..worker import WorkerPool
from .integrations import build_router

ProtectionMode = Literal["dry_run", "manual_approval", "auto_recovery", "auto_replace", "separate_output"]

SORTS = {
    "size": "size_bytes", "savings": "m.size_bytes - {estimate}", "savings_pct": "{percent}",
    "bitrate": "bitrate", "title": "COALESCE(series, title) COLLATE NOCASE", "duration": "duration_s",
    "codec": "video_codec", "resolution": "height", "modified": "mtime_ns", "status": "m.status",
    "season": "season", "episode": "episode",
}


class LibraryIn(BaseModel):
    name: str
    kind: Literal["movies", "tv", "other"]
    root_path: str
    temp_path: str | None = None
    recovery_path: str | None = None
    profile: str = profiles.DEFAULT_PROFILE
    enabled: bool = True
    watch: bool = False
    min_size_bytes: int = Field(0, ge=0)
    min_savings_pct: float = Field(0, ge=0, lt=100)  # legacy automatic replacement permission only
    protection_mode: ProtectionMode = "manual_approval"
    hardware: Literal["auto", "gpu", "cpu"] = "auto"
    auto_optimize: bool = False
    settle_seconds: int = Field(120, ge=10, le=86400)
    add_synced_subtitles: bool = True
    download_subtitles: bool = False
    subtitle_tracks: Literal["keep", "text", "languages"] = "keep"
    subtitle_languages: list[str] | None = None  # to download; without it the user's languages
    allow_hearing_impaired: bool = False
    ignore_patterns: list[str] = Field(default_factory=list)


class LibraryPatch(BaseModel):
    name: str | None = None
    temp_path: str | None = None
    recovery_path: str | None = None
    profile: str | None = None
    enabled: bool | None = None
    watch: bool | None = None
    min_size_bytes: int | None = Field(None, ge=0)
    min_savings_pct: float | None = Field(None, ge=0, lt=100)
    protection_mode: ProtectionMode | None = None
    hardware: Literal["auto", "gpu", "cpu"] | None = None
    auto_optimize: bool | None = None
    settle_seconds: int | None = Field(None, ge=10, le=86400)
    add_synced_subtitles: bool | None = None
    download_subtitles: bool | None = None
    subtitle_tracks: Literal["keep", "text", "languages"] | None = None
    subtitle_languages: list[str] | None = None
    allow_hearing_impaired: bool | None = None
    ignore_patterns: list[str] | None = None


class EnqueueIn(BaseModel):
    media_ids: list[int] = Field(default_factory=list)
    series: str | None = None
    season: int | None = None
    library_id: int | None = None
    only_eligible: bool = True
    convert_again: bool = False  # also files that were already converted; without it they are only reported
    profile: str | None = None
    codec: Literal["hevc", "h264", "av1"] | None = None  # instead of the format of the profile
    hardware: Literal["auto", "gpu", "cpu"] | None = None  # instead of the choice of the library
    custom: custom_profiles.ProfileIn | None = None  # settings for this conversion, instead of the three above
    check_subtitles: bool | None = None  # instead of the subtitle settings of the library
    # Existing tracks; None follows the library, and "auto" keeps only the user's languages when there are many.
    subtitle_tracks: Literal["keep", "text", "languages", "auto", "choose"] | None = None
    keep_tracks: list[int] | None = Field(None, max_length=200)  # for "choose": positions, counted from 0
    remove_last: bool = False  # the user agreed to lose the only subtitle in a language
    priority: int = 0


class OpenIn(BaseModel):
    file: Literal["original", "converted"]
    how: Literal["folder", "player"]


class SubtitleSyncIn(BaseModel):
    media_ids: list[int] = Field(default_factory=list)
    series: str | None = None
    season: int | None = None
    library_id: int | None = None
    force: bool = False
    language: str | None = Field(None, max_length=20)  # only tracks in this language


class FolderIn(BaseModel):
    path: str | None = Field(None, max_length=1000)


class PresetFile(BaseModel):
    content: dict


class FindSubtitlesIn(BaseModel):
    language: str = Field(max_length=20)
    source: Literal["plex", "opensubtitles", "subsource"] | None = None  # None: all that are on


class EmbedIn(BaseModel):
    embed: bool


class AddSubtitleIn(BaseModel):
    language: str = Field(max_length=20)
    number: int | None = None  # in the list of the last search; None tries the best few
    embed: bool = False  # also add it as a track when the video is converted


class SubtitleFileIn(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    data: str = Field(max_length=MAX_SUBTITLE_BYTES * 4 // 3 + 4)  # base64
    language: str = Field(max_length=20)
    forced: bool = False
    check: bool = True  # compare it with the speech, and correct the timing
    embed: bool = False


class FindAllIn(BaseModel):
    group: Literal["picture", "missing"] | None = None
    media_ids: list[int] | None = Field(None, max_length=10000)  # instead of a group: those of these that need one
    source: Literal["plex", "opensubtitles", "subsource"] | None = None
    embed: bool = False
    language: str | None = Field(None, max_length=20)  # instead of the user's first one


class SyncAllIn(BaseModel):
    language: str | None = Field(None, max_length=20)


class SourceIn(BaseModel):
    id: Literal["plex", "opensubtitles", "subsource"]
    enabled: bool


class KeyIn(BaseModel):
    key: SecretStr = Field(min_length=1, max_length=500)


class AccountIn(BaseModel):
    username: str = Field(min_length=1, max_length=200)
    password: SecretStr = Field(min_length=1, max_length=500)


class MoveIn(BaseModel):
    before_job_id: int | None = None
    priority: int | None = None


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    settings.ensure_dirs()
    pathmap.same_drives({**folders.my_drives(), **_drives(settings)})
    db = Database(settings.db_path)
    scan = scanner.Scanner(db, settings.ffprobe_path)
    pool = WorkerPool(db, settings.data_dir, settings.handbrake_path, settings.ffprobe_path, settings.ffmpeg_path)
    subs = subtitles.SubtitleWorker(db, settings.data_dir, pool, settings.ffmpeg_path)
    watch = watcher.Watcher(db, scan)
    hub = Integrations(db, watch, hold=pool.hold)
    pool.on_replaced, pool.on_added = hub.replaced, hub.added
    pool.plex_subtitles = PlexSubtitles(hub, settings.data_dir / "cache" / "plex-subtitles")

    releases = updates.ReleaseChecks(db)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if settings.start_workers:
            pool.start()
            subs.start()
            watch.start()
            hub.start()
        db.event("info", "system", f"Started version {__version__}; data in {settings.data_dir}")
        task = asyncio.create_task(releases.run()) if settings.start_workers else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            hub.stop()
            watch.stop()
            subs.stop()
            pool.stop()
            pool.provider.close()

    app = FastAPI(title="Media Optimizer", version=__version__, lifespan=lifespan)
    hardware_lock = threading.Lock()

    @app.middleware("http")
    async def local_request(request: Request, call_next):
        # Native clients (including authenticated webhooks) do not send browser headers.
        host = request.headers.get("host", "").lower()
        allowed = {f"{name}:{settings.port}" for name in ("localhost", "127.0.0.1", "[::1]")}
        if settings.port == 80:
            allowed.update(("localhost", "127.0.0.1", "[::1]"))
        if request.client and request.client.host == "testclient":
            allowed.add("testserver")
        if host not in allowed or len(request.headers.getlist("host")) != 1:
            return JSONResponse({"detail": "unexpected local address"}, status_code=400)
        origin = request.headers.get("origin")
        site = request.headers.get("sec-fetch-site")
        if (origin is not None and origin.lower() != f"http://{host}") or (
                request.method not in ("HEAD", "GET", "OPTIONS") and site not in (None, "same-origin", "none")):
            return JSONResponse({"detail": "open Media Optimizer directly on this computer"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        return response
    app.state.db, app.state.scanner, app.state.pool, app.state.settings = db, scan, pool, settings
    app.state.subs, app.state.watcher, app.state.integrations = subs, watch, hub

    @app.exception_handler(RequestValidationError)
    def refused_input(_request, e: RequestValidationError):
        """As usual, but without repeating what was sent: it can be a password."""
        return JSONResponse({"detail": [{k: x[k] for k in ("type", "loc", "msg")} for x in e.errors()]}, 422)

    # ---- system ---------------------------------------------------------
    @app.get("/api/system/status")
    def system_status():
        hb = pool.hb or handbrake.detect(settings.handbrake_path, settings.data_dir)
        assets = settings.web_dir / "assets"
        ui_hash = next((p.name for p in sorted(assets.glob("index-*.js"))), None) if assets.is_dir() else None
        q_row = db.one("SELECT "
                       "SUM(CASE WHEN status IN ('queued','preparing','converting','verifying','replacing') "
                       "THEN 1 ELSE 0 END) AS queue, "
                       "SUM(CASE WHEN status='review_required' THEN 1 ELSE 0 END) AS review "
                       "FROM jobs")
        s_row = db.one("SELECT SUM(CASE WHEN status IN ('review_required','needs_review','failed') "
                       "THEN 1 ELSE 0 END) AS subs "
                       "FROM subtitles")
        tested_ver = pool.setting("hw_tested_version", None)
        dismissed_ver = pool.setting("hw_test_dismissed_version", None)
        ffmpeg_exe = find_executable("ffmpeg", settings.ffmpeg_path)
        has_engines = bool(hb and hb.path and ffmpeg_exe)
        has_setup = bool(pool.setting("welcome_done", False) or db.one("SELECT 1 FROM libraries"))
        hw_test_needed = bool(has_engines and has_setup and tested_ver != __version__ and dismissed_ver != __version__)
        return {
            "version": __version__,
            "data_dir": str(settings.data_dir),
            "service": settings.is_service, "can_open_files": opener.available(settings),
            "workers_running": settings.start_workers and not pool.paused.is_set(),
            "paused": pool.paused.is_set(), "held": pool.held, "in_schedule": pool._in_schedule(),
            "ui_hash": ui_hash,
            "updates": releases.status(),
            "counts": {
                "queue": (q_row["queue"] or 0) if q_row else 0,
                "review": (q_row["review"] or 0) if q_row else 0,
                "subtitles": (s_row["subs"] or 0) if s_row else 0,
            },
            "engines": {
                "handbrake": {"path": hb.path if hb else None, "version": hb.version if hb else None,
                              "encoders": hb.encoders if hb else [],
                              "hardware_encoders": hb.hardware_encoders if hb else []},
                "ffprobe": {"path": find_executable("ffprobe", settings.ffprobe_path),
                            "version": ffprobe.version(settings.ffprobe_path)},
                "ffmpeg": {"path": ffmpeg_exe},
                "dynamic_hdr": {"missing": dynamic_hdr.missing_tools()},
                "ffsubsync": {"version": subsync.version()},
            },
            "verified_hw_encoders": pool.setting("verified_hw_encoders", []),
            "cpu_encoders": pool.setting("cpu_encoders", {}),
            "hw_tested_version": tested_ver,
            "hw_test_needed": hw_test_needed,
            "secret_store": secrets.store(),
        }

    @app.post("/api/system/check-updates")
    async def check_updates():
        return await releases.check(manual=True)

    @app.post("/api/system/hardware-test")
    def hardware_test(sample_media_id: int | None = None):
        """Try each graphics encoder on a short clip: one made for the purpose, or a given video."""
        if not hardware_lock.acquire(blocking=False):
            raise HTTPException(409, "a hardware test is already running")
        try:
            return run_hardware_test(sample_media_id)
        finally:
            hardware_lock.release()

    def run_hardware_test(sample_media_id):
        hb = pool.hb or handbrake.detect(settings.handbrake_path, settings.data_dir)
        if not hb:
            raise HTTPException(400, "HandBrakeCLI not found")
        clip = pool.work_dir / "hardware-test.mkv"
        speeds = {}
        split_speeds = {}
        verify_speeds = {}
        cpu_speeds = {}
        if sample_media_id is None:
            try:
                ffmpeg.make_test_clip(clip, settings.ffmpeg_path)
            except (OSError, RuntimeError, subprocess.SubprocessError) as e:
                raise HTTPException(400, f"could not make a test clip: {e}") from None
            sample = str(clip)
        else:
            m = db.one("SELECT path FROM media_files WHERE id=?", (sample_media_id,))
            if not m:
                raise HTTPException(404, "media not found")
            sample = m["path"]
        try:
            results = {e: handbrake.test_encoder(hb.path, e, sample, pool.work_dir) for e in hb.hardware_encoders}
            for cenc in handbrake.CPU_BENCHMARK:
                if cenc in hb.encoders:
                    try:
                        fps = handbrake.measure_cpu_encoder(hb.path, cenc, sample, pool.work_dir)
                    except (OSError, RuntimeError, subprocess.SubprocessError) as e:
                        db.event("warning", "system", f"Could not time processor encoder {cenc}: {e}")
                        continue
                    if fps:
                        cpu_speeds[cenc] = fps
            for enc in ("nvenc_h265_10bit", "qsv_h265_10bit"):
                if results.get(enc):
                    decoder = handbrake.decoder_for(enc, [])
                    try:
                        ffmpeg.make_4k_clip(clip, decoder, settings.ffmpeg_path)
                        speed = handbrake.measure_decoding(hb.path, enc, decoder, str(clip),
                                                           ffmpeg.CLIP_4K_FRAMES, pool.work_dir)
                    except (OSError, RuntimeError, subprocess.SubprocessError) as e:
                        db.event("warning", "system", f"Could not time decoding with {decoder}: {e}")
                        continue
                    if speed:
                        speeds[decoder] = speed
                    if enc == "nvenc_h265_10bit":
                        split_dec = "nvdec" if speed else None
                        for senc in handbrake.SPLIT_BENCHMARK:
                            if not results.get(senc):
                                continue
                            try:
                                sp = handbrake.measure_split_encode(
                                    hb.path, senc, str(clip), handbrake.SPLIT_TEST_SECONDS * 24,
                                    pool.work_dir, decoder=split_dec)
                            except (OSError, RuntimeError, subprocess.SubprocessError) as e:
                                db.event("warning", "system", f"Could not time split-frame with {senc}: {e}")
                                continue
                            if sp:
                                split_speeds[senc] = sp
                        try:
                            vs = verify.measure_hw_verify(str(clip), ffmpeg.CLIP_4K_FRAMES,
                                                          settings.ffmpeg_path, pool.work_dir)
                        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
                            db.event("warning", "system", f"Could not time CUDA file verification: {e}")
                            vs = None
                        if vs:
                            verify_speeds["cuda"] = vs
        finally:
            clip.unlink(missing_ok=True)
        ok = [e for e, v in results.items() if v]
        _set(db, "verified_hw_encoders", ok)
        _set(db, "hw_decoding", speeds)
        _set(db, "hw_split_encode", split_speeds)
        _set(db, "hw_verify", verify_speeds)
        _set(db, "cpu_encoders", cpu_speeds)
        _set(db, "hw_tested_version", __version__)
        _set(db, "hw_test_dismissed_version", None)
        return {"tested": results, "verified": ok, "decoding": speeds,
                "split_encode": split_speeds, "verify": verify_speeds,
                "cpu_encoders": cpu_speeds, "tested_version": __version__}

    @app.get("/api/settings")
    def get_settings():
        saved = {r["key"]: json.loads(r["value"])
                 for r in db.query("SELECT * FROM settings WHERE key NOT LIKE 'integration%'")}
        return {**saved, "subtitle_languages": subtitles.my_languages(db)}

    @app.put("/api/settings/{key}")
    def put_setting(key: str, value: dict):
        allowed = {"cpu_workers", "gpu_workers", "processing_window", "decode_check", "subtitle_vad",
                   movein.NOTICE, "opensubtitles_max_candidates", "watch_rescan_minutes", "pause_while_streaming",
                   "converted_suffix", "welcome_done", "subtitle_languages", "keep_dynamic_hdr",
                   "keep_originals", updates.ENABLED, "split_encode", "gpu_verify",
                   "hw_test_dismissed_version"}
        if key not in allowed:
            raise HTTPException(400, f"unknown setting; allowed: {sorted(allowed)}")
        new = value.get("value")
        if key in ("cpu_workers", "gpu_workers") and (type(new) is not int or not 0 <= new <= 8):
            raise HTTPException(400, f"{key} must be a whole number from 0 to 8")
        if key == "processing_window" and not _valid_window(new):
            raise HTTPException(400, "processing_window needs a different start and end time, such as 23:00 and 07:00")
        if key == "decode_check" and new not in verify.DECODE_MODES:
            raise HTTPException(400, f"decode_check must be one of {list(verify.DECODE_MODES)}")
        if key == "split_encode" and new not in handbrake.SPLIT_MODES:
            raise HTTPException(400, f"split_encode must be one of {list(handbrake.SPLIT_MODES)}")
        if key == "gpu_verify" and new not in verify.HW_VERIFY_MODES:
            raise HTTPException(400, f"gpu_verify must be one of {list(verify.HW_VERIFY_MODES)}")
        if key == "hw_test_dismissed_version" and new is not None and (
                type(new) is not str or not 0 < len(new) <= 40):
            raise HTTPException(400, "hw_test_dismissed_version must be a version string or null")
        switches = ("pause_while_streaming", "welcome_done", "keep_dynamic_hdr", "keep_originals", updates.ENABLED)
        if key in switches and type(new) is not bool:
            raise HTTPException(400, f"{key} must be true or false")
        if key == "converted_suffix" and (problem := converted.suffix_problem(new)):
            raise HTTPException(400, problem)
        if key == movein.NOTICE and new is not None:
            raise HTTPException(400, f"{key} can only be cleared")
        if key == "subtitle_languages" and not (isinstance(new, list) and new and len(set(map(str, new))) == len(new)
                                                and all(x in subtitles.LANGUAGE_NAMES for x in map(str, new))):
            raise HTTPException(400, "subtitle_languages must be a list of one or more codes of "
                                     "/api/subtitle-languages, each once")
        if key == "subtitle_vad" and value.get("value") not in subsync.VADS:
            raise HTTPException(400, f"subtitle_vad must be one of {list(subsync.VADS)}")
        if key == "opensubtitles_max_candidates" and value.get("value") not in range(1, 11):
            raise HTTPException(400, "opensubtitles_max_candidates must be a whole number from 1 to 10")
        if key == "watch_rescan_minutes" and (type(value.get("value")) is not int or
                                              value["value"] not in range(1, 1441)):
            raise HTTPException(400, "watch_rescan_minutes must be a whole number from 1 to 1440")
        _set(db, key, value.get("value"))
        if key in ("cpu_workers", "gpu_workers"):
            pool.apply_worker_counts()
        if key in ("converted_suffix", "keep_dynamic_hdr"):
            for r in db.query("SELECT DISTINCT profile FROM libraries"):
                scan.reapply_rules(r["profile"])
        return {"ok": True}

    load = sysload.Monitor()

    @app.get("/api/system/load")
    def system_load():
        """How busy this computer was in the last minute. Parts that cannot be read are null."""
        return load.history()

    @app.post("/api/system/pause")
    def pause(paused: bool = True):
        pool.paused.set() if paused else pool.paused.clear()
        return {"paused": pool.paused.is_set()}

    @app.get("/api/events")
    def events(limit: int = Query(200, ge=1, le=2000)):
        return db.query("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))

    # ---- libraries ------------------------------------------------------
    @app.get("/api/libraries")
    def list_libraries():
        libs = db.query("SELECT * FROM libraries ORDER BY name")
        for lib in libs:
            lib["ignore_patterns"] = json.loads(lib["ignore_patterns"])
            lib["subtitle_languages"] = json.loads(lib["subtitle_languages"])
            lib["reachable"] = os.path.isdir(lib["root_path"])
            lib["disk"] = scanner.disk_usage(lib["root_path"])
            lib["stats"] = scanner.library_stats(db, lib["id"])
        return libs

    @app.post("/api/libraries", status_code=201)
    def create_library(body: LibraryIn):
        _check_profile(db, body.profile)
        root = str(Path(folders.network_path(body.root_path, _drives(settings))))
        mine = {} if settings.is_service else folders.my_drives()
        shared = str(Path(folders.network_path(root, mine)))
        if shared != root and os.path.isdir(shared):  # the background service would not know the drive letter
            root = shared
        if not os.path.isdir(root):
            raise HTTPException(400, _no_folder(root, settings))
        if not os.access(root, os.R_OK):
            raise HTTPException(400, "folder is not readable by this service account")
        with db.tx():
            return insert_library(body, root, mine)

    def library_values(row):
        for field in ("ignore_patterns", "subtitle_languages"):
            row[field] = json.loads(row[field])
        return row

    def insert_library(body, root, mine):
        for other in db.query("SELECT root_path, temp_path, recovery_path FROM libraries"):
            if any(other[k] and _overlaps(root, other[k]) for k in ("temp_path", "recovery_path")):
                raise HTTPException(409, "this folder overlaps a recovery or temporary folder")
            if _overlaps(folders.network_path(root, mine), folders.network_path(other["root_path"], mine)):
                raise HTTPException(409, "This folder is already covered by a library, or contains one: "
                                         + other["root_path"])
        d = body.model_dump()
        d["root_path"] = root
        _check_own_folders(db, d, settings, root)
        d["ignore_patterns"] = json.dumps(d["ignore_patterns"])
        d["subtitle_languages"] = _languages(subtitles.my_languages(db) if d["subtitle_languages"] is None
                                             else d["subtitle_languages"])
        cols = list(d)
        cur = db.execute(f"INSERT INTO libraries ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                         [d[c] for c in cols])
        return library_values(db.one("SELECT * FROM libraries WHERE id=?", (cur.lastrowid,)))

    # POST, so that a page from another site cannot make this computer open a network path.
    @app.post("/api/folders")
    def list_folders(body: FolderIn):
        """Folder names for the folder picker. Without a path: the drives."""
        try:
            return folders.listing(body.path, _drives(settings))
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except OSError:
            raise HTTPException(400, _no_folder(body.path, settings)) from None

    @app.post("/api/folders/suggestions")
    def suggest_folders():
        return folders.suggestions()

    @app.patch("/api/libraries/{lib_id}")
    def patch_library(lib_id: int, body: LibraryPatch):
        with db.tx():
            existing = db.one("SELECT * FROM libraries WHERE id=?", (lib_id,))
            if not existing:
                raise HTTPException(404, "library not found")
            return update_library(lib_id, body, existing)

    def update_library(lib_id, body, existing):
        d = {k: v for k, v in body.model_dump().items() if v is not None}
        if "profile" in d:
            _check_profile(db, d["profile"])
        if "name" in d and not d["name"].strip():
            raise HTTPException(400, "the library needs a name")
        _check_own_folders(db, d, settings, current=existing["root_path"])
        if "ignore_patterns" in d:
            d["ignore_patterns"] = json.dumps(d["ignore_patterns"])
        if "subtitle_languages" in d:
            d["subtitle_languages"] = _languages(d["subtitle_languages"])
        if d.get("watch"):
            # Switched on (again): what is there now is not "new".
            if db.execute("UPDATE libraries SET watch_baseline=0 WHERE id=? AND watch=0", (lib_id,)).rowcount:
                db.execute("UPDATE media_files SET arrived=0 WHERE library_id=?", (lib_id,))
                watch.rescan_soon(lib_id)
        if d:
            db.execute(f"UPDATE libraries SET {', '.join(f'{k}=?' for k in d)} WHERE id=?", [*d.values(), lib_id])
        if d.keys() - {"name", "watch", "ignore_patterns", "subtitle_languages", "recovery_path", "temp_path"}:
            scan.reapply_rules(d.get("profile", existing["profile"]))
        return library_values(db.one("SELECT * FROM libraries WHERE id=?", (lib_id,)))

    @app.delete("/api/libraries/{lib_id}")
    def delete_library(lib_id: int):
        """Removes the library from the app only. Media files are never deleted."""
        with scan._lock, db.tx():
            lib = db.one("SELECT root_path FROM libraries WHERE id=?", (lib_id,))
            if not lib:
                raise HTTPException(404, "library not found")
            sub_ids = {r["id"] for r in db.query("SELECT s.id FROM subtitles s JOIN media_files m "
                                                 "ON m.id=s.media_id WHERE m.library_id=?", (lib_id,))}
            if pool.replacer.has_library_journal(lib["root_path"], sub_ids):
                raise HTTPException(409, "resolve pending file recovery before removing the library")
            if (lib_id in scan.states and scan.states[lib_id].running) or lib_id in scan.processing:
                raise HTTPException(409, "wait for the library scan to finish")
            if db.one("SELECT 1 FROM jobs j JOIN media_files m ON m.id=j.media_id WHERE m.library_id=? AND "
                      "(j.status IN ('queued','preparing','converting','verifying','review_required','replacing') "
                      "OR j.replacement_state IN ('deferred','pending'))", (lib_id,)) or db.one(
                      "SELECT 1 FROM subtitles s JOIN media_files m ON m.id=s.media_id WHERE m.library_id=? AND "
                      "s.status IN ('queued','syncing','applying','review_required','preparing')", (lib_id,)):
                raise HTTPException(409, "resolve pending conversions, recoveries and subtitle jobs first")
            db.execute("DELETE FROM libraries WHERE id=?", (lib_id,))
        return {"ok": True}

    @app.post("/api/libraries/{lib_id}/scan")
    def scan_library(lib_id: int):
        if not db.one("SELECT id FROM libraries WHERE id=?", (lib_id,)):
            raise HTTPException(404)
        return {"started": scan.start(lib_id)}

    @app.post("/api/libraries/{lib_id}/scan/pause")
    def pause_scan(lib_id: int, paused: bool = True):
        scan.pause(lib_id, paused)
        return {"ok": True}

    @app.post("/api/libraries/{lib_id}/scan/cancel")
    def cancel_scan(lib_id: int):
        scan.cancel(lib_id)
        return {"ok": True}

    @app.get("/api/scans")
    def scans():
        return scan.status()

    # ---- media ----------------------------------------------------------
    @app.get("/api/media")
    def list_media(
        library_id: int | None = None, kind: str | None = None, q: str | None = None,
        codec: str | None = None, resolution: str | None = None, status: str | None = None,
        hdr: str | None = None, series: str | None = None, season: int | None = None,
        min_savings_pct: float | None = Query(None, ge=0, le=100),
        sort: str = "size", order: Literal["asc", "desc"] = "desc",
        limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
    ):
        base_where, base_params = ["m.missing=0"], []
        for col, val in (("m.library_id", library_id), ("l.kind", kind), ("m.video_codec", codec),
                         ("m.resolution", resolution), ("m.series", series),
                         ("m.season", season)):
            if val is not None:
                base_where.append(f"{col}=?")
                base_params.append(val)
        if hdr is not None:
            base_where.append("m.hdr IS NOT NULL" if hdr == "any" else "m.hdr=?")
            if hdr != "any":
                base_params.append(hdr)
        if q:
            base_where.append("(m.title LIKE ? OR m.series LIKE ? OR m.rel_path LIKE ?)")
            base_params += [f"%{q}%"] * 3
        # A previous result for this file and library profile is a better guide than
        # the scan estimate. Never borrow a different source, profile or failed encode.
        tables = "media_files m JOIN libraries l ON l.id=m.library_id"
        previous = "NULL"
        if kind == "movies":
            tables += """ LEFT JOIN (
                SELECT media_id, profile, source_size, source_mtime_ns, MAX(id) AS job_id FROM jobs
                WHERE status IN ('rejected','review_required') AND output_size > 0
                AND (verified_sha256 IS NOT NULL OR message LIKE 'rejected: savings above threshold (%'
                     OR message LIKE 'rejected: output smaller (%')
                GROUP BY media_id, profile, source_size, source_mtime_ns
            ) last_run ON last_run.media_id=m.id AND last_run.profile=l.profile
                AND last_run.source_size=m.size_bytes AND last_run.source_mtime_ns=m.mtime_ns
            LEFT JOIN jobs prev ON prev.id=last_run.job_id"""
            previous = "prev.output_size"
        estimate = f"COALESCE({previous}, m.est_size_bytes)"
        percent = f"(100.0 * (m.size_bytes - {estimate}) / NULLIF(m.size_bytes, 0))"
        if min_savings_pct is not None:
            base_where.append(f"{percent} >= ?")
            base_params.append(min_savings_pct)
        col = SORTS.get(sort)
        if not col:
            raise HTTPException(400, f"sort must be one of {sorted(SORTS)}")
        col = col.format(estimate=estimate, percent=percent)
        where, params = list(base_where), list(base_params)
        if status is not None:
            if status == "dolby_vision":
                where.append("m.status='needs_review' AND m.hdr LIKE 'DV%'")
            else:
                sts = jobs.RUNNING + ("queued",) if status == "queued" else (status,)  # as counted below
                where.append(f"m.status IN ({','.join('?' * len(sts))})")
                params += sts
        bw = " AND ".join(base_where)
        w = " AND ".join(where)
        counts_row = db.one(
            f"SELECT COUNT(*) AS all_count, "
            f"COALESCE(SUM(CASE WHEN m.status='eligible' THEN 1 ELSE 0 END), 0) AS eligible, "
            f"COALESCE(SUM(CASE WHEN m.status='needs_review' AND m.hdr LIKE 'DV%' "
            f"THEN 1 ELSE 0 END), 0) AS dolby_vision, "
            f"COALESCE(SUM(CASE WHEN m.status='needs_review' THEN 1 ELSE 0 END), 0) AS needs_review, "
            f"COALESCE(SUM(CASE WHEN m.status='skipped' THEN 1 ELSE 0 END), 0) AS skipped, "
            f"COALESCE(SUM(CASE WHEN m.status IN ('queued','preparing','converting','verifying','replacing') "
            f"THEN 1 ELSE 0 END), 0) AS queued, "
            f"COALESCE(SUM(CASE WHEN m.status='review_required' THEN 1 ELSE 0 END), 0) AS review_required, "
            f"COALESCE(SUM(CASE WHEN m.status='completed' THEN 1 ELSE 0 END), 0) AS completed, "
            f"COALESCE(SUM(CASE WHEN m.status='failed' THEN 1 ELSE 0 END), 0) AS failed "
            f"FROM {tables} WHERE {bw}",
            base_params,
        )
        counts = {
            "all": counts_row["all_count"] if counts_row else 0,
            "eligible": counts_row["eligible"] if counts_row else 0,
            "dolby_vision": counts_row["dolby_vision"] if counts_row else 0,
            "needs_review": counts_row["needs_review"] if counts_row else 0,
            "skipped": counts_row["skipped"] if counts_row else 0,
            "queued": counts_row["queued"] if counts_row else 0,
            "review_required": counts_row["review_required"] if counts_row else 0,
            "completed": counts_row["completed"] if counts_row else 0,
            "failed": counts_row["failed"] if counts_row else 0,
        }
        total = db.one(f"SELECT COUNT(*) n FROM {tables} WHERE {w}", params)
        rows = db.query(
            f"SELECT m.id, m.library_id, l.kind, m.path, m.rel_path, m.title, m.year, m.series, m.season, m.episode, "
            f"m.size_bytes, {estimate} AS est_size_bytes, {previous} AS last_output_size, "
            f"m.container, m.duration_s, m.bitrate, m.video_codec, m.width, m.height, "
            f"m.resolution, m.fps, m.bit_depth, m.hdr, m.audio_codecs, m.audio_count, m.subtitle_count, "
            f"m.chapter_count, m.status, m.optimized_profile, m.nlink, m.probe_error, "
            f"m.converted_at, m.converted_with, m.converted_copy, "
            # Has subtitles, but none in a plain text format.
            f"NULLIF({batch.SUBS_KIND.format('m.id')}, 'text') AS subs_need_transcode "
            f"FROM {tables} WHERE {w} "
            f"ORDER BY {col} {order.upper()} NULLS LAST, m.id LIMIT ? OFFSET ?",
            [*params, limit, offset])
        ending, names = converted.suffix(db), profiles.names(db)
        for r in rows:
            if was := converted.describe(r, ending):
                was["with"] = names.get(was["with"], was["with"])
            r["converted"] = was
        batch.explain(db, rows)
        return {"total": total["n"], "items": rows, "counts": counts}

    def _read_track_names(m: dict) -> None:
        """Scans before 2026-12-17 missed the names of subtitle tracks in MP4 files."""
        subs = (m["probe"] or {}).get("subtitles") or []
        if not subs or "hearing_impaired" in subs[0] or not m["path"].lower().endswith((".mp4", ".m4v", ".mov")):
            return
        try:
            found = ffprobe.probe(m["path"], settings.ffprobe_path, timeout=20)[0].to_dict()["subtitles"]
        except (ffprobe.ProbeError, OSError):
            return  # only the names are missing
        if [(s["codec"], s["language"]) for s in found] == [(s["codec"], s["language"]) for s in subs]:
            m["probe"]["subtitles"] = found
            db.execute("UPDATE media_files SET probe_json=? WHERE id=?", (json.dumps(m["probe"]), m["id"]))

    @app.get("/api/media/{media_id}")
    def media_detail(media_id: int):
        m = db.one("SELECT * FROM media_files WHERE id=?", (media_id,))
        if not m:
            raise HTTPException(404)
        m["probe"] = json.loads(m.pop("probe_json") or "null")
        _read_track_names(m)
        m["jobs"] = db.query("SELECT id, status, profile, message, source_size, output_size, "
                             "created_at, finished_at FROM jobs "
                             "WHERE media_id=? ORDER BY id DESC", (media_id,))
        return m

    @app.get("/api/tv/series")
    def tv_series(library_id: int | None = None):
        where, params = "m.missing=0 AND l.kind='tv'", []
        if library_id:
            where += " AND m.library_id=?"
            params.append(library_id)
        return db.query(
            f"SELECT m.series, COUNT(DISTINCT m.season) seasons, COUNT(*) episodes, SUM(m.size_bytes) size_bytes, "
            f"SUM(CASE WHEN m.status='eligible' THEN m.size_bytes - m.est_size_bytes ELSE 0 END) est_savings_bytes "
            f"FROM media_files m JOIN libraries l ON l.id=m.library_id WHERE {where} "
            f"GROUP BY m.series ORDER BY size_bytes DESC", params)

    @app.get("/api/stats")
    def stats():
        s = scanner.library_stats(db)
        roots = [r["root_path"] for r in db.query("SELECT root_path FROM libraries")]
        disks, seen = [], set()
        for r in roots:
            du = scanner.disk_usage(r)
            if du and (du["total"], du["free"]) not in seen:
                seen.add((du["total"], du["free"]))
                disks.append({"path": r, **du})
        rec = db.one("SELECT COALESCE(SUM(recovered_bytes),0) freed, "
                     "COALESCE(SUM(source_size - output_size),0) saved, COUNT(*) n FROM jobs "
                     "WHERE status='completed' AND replacement_state IS NOT NULL")
        s.update({
            "disks": disks,
            "actual_recovered_bytes": rec["freed"], "compression_savings_bytes": rec["saved"],
            "completed_jobs": rec["n"],
            "failed_jobs": db.one("SELECT COUNT(*) n FROM jobs WHERE status='failed'")["n"],
            "largest": db.query("SELECT id, title, series, season, episode, size_bytes, resolution, video_codec "
                                "FROM media_files WHERE missing=0 ORDER BY size_bytes DESC LIMIT 10"),
        })
        return s

    # ---- profiles -------------------------------------------------------
    @app.get("/api/profiles")
    def get_profiles():
        used: dict[str, list[str]] = {}
        for lib in db.query("SELECT name, profile FROM libraries ORDER BY name"):
            used.setdefault(lib["profile"], []).append(lib["name"])
        return [{**p, "used_by": used.get(p["key"], [])} for p in profiles.list_profiles(db)]

    @app.post("/api/profiles", status_code=201)
    def create_profile(body: custom_profiles.ProfileIn):
        with _refused():
            return custom_profiles.create(db, body)

    @app.put("/api/profiles/{key}")
    def update_profile(key: str, body: custom_profiles.ProfileIn):
        with _refused():
            p = custom_profiles.update(db, key, body)
        scan.reapply_rules(key)
        return p

    @app.delete("/api/profiles/{key}")
    def delete_profile(key: str):
        with _refused():
            custom_profiles.delete(db, key)
        return {"ok": True}

    @app.post("/api/profiles/preview")
    def preview_profile(body: custom_profiles.ProfileIn):
        """The HandBrake command for an imaginary film, so nothing is read or converted."""
        prof = custom_profiles.build(body)
        hb = pool.hb
        verified = pool.setting("verified_hw_encoders", [])
        enc, where = profiles.choose_encoder(prof, "auto", verified, hb.encoders if hb else [])
        decoder = handbrake.choose_decoder(prof, enc, verified, pool.setting("hw_decoding", {}))
        notes = custom_profiles.warnings(body)
        if body.encoder not in ("auto", "cpu") and body.encoder not in verified:
            notes.insert(0, f"{body.encoder} has not passed the graphics card test on this computer, so the "
                            "processor is used.")
        if body.decoding == "gpu" and not decoder:
            notes.insert(0, "No graphics card that can decode has passed the test here, so the processor is used.")
        info = ffprobe.MediaInfo(
            audio=[ffprobe.AudioTrack("truehd", None, 8, "eng", True), ffprobe.AudioTrack("ac3", None, 6, "eng", False),
                   ffprobe.AudioTrack("ac3", None, 2, "fra", False)],
            subtitles=[ffprobe.SubtitleTrack("subrip", "eng", False, False),
                       ffprobe.SubtitleTrack("subrip", "fra", False, False)])
        ext = ".mp4" if body.container == "av_mp4" else ".mkv"
        cmd = handbrake.build_command("HandBrakeCLI", "Film.mkv", f"Film (new){ext}", prof, enc, info, decoder)
        film = {"duration_s": 7200, "size_bytes": 27 * 10**9, "bitrate": 30_000_000, "width": 1920, "height": 1080,
                "fps": 24, "video_codec": "h264", "audio_codecs": "truehd,ac3"}
        return {"command": subprocess.list2cmdline(cmd), "encoder": enc, "uses": where,
                "decodes_on": "gpu" if decoder else "cpu", "warnings": notes,
                "example": {"from": film["size_bytes"], "to": rules.estimate_size(film, prof)}}

    @app.post("/api/profiles/import")
    def import_presets(body: PresetFile):
        """Reads a HandBrake preset export. Nothing is saved until the user saves a profile."""
        with _refused():
            return custom_profiles.read_presets(body.content)

    # ---- queue ----------------------------------------------------------
    @app.get("/api/queue")
    def queue(status: str | None = None):
        sts = tuple(status.split(",")) if status else jobs.ACTIVE
        # checking: compares subtitles with the speech now, which can be skipped
        return [{**j, "checking": j["id"] in pool.checking} for j in jobs.list_jobs(db, sts)]

    @app.get("/api/history")
    def history(limit: int = Query(200, ge=1, le=2000)):
        return jobs.list_jobs(db, jobs.FINAL, limit)

    def _check_custom(p: custom_profiles.ProfileIn) -> None:
        if p.encoder not in ("auto", "cpu", *pool.setting("verified_hw_encoders", [])):
            raise HTTPException(400, f"{p.encoder} has not passed the graphics test on this computer")

    @app.post("/api/queue")
    def enqueue(body: EnqueueIn):
        if body.profile:
            _check_profile(db, body.profile)
        ids = _selected(db, body, body.only_eligible)
        tracks_wanted = _track_choice(db, body, ids)
        if body.custom:
            _check_custom(body.custom)
            body.profile, body.codec, body.hardware = custom_profiles.once(db, body.custom), None, "auto"
        return jobs.enqueue(db, ids, body.profile, body.priority, body.hardware, again=body.convert_again,
                            codec=body.codec, check_subtitles=body.check_subtitles,
                            subtitle_tracks=tracks_wanted)

    @app.post("/api/queue/preview")
    def preview_queue(body: EnqueueIn):
        """What the same request to /api/queue would do. Nothing is added."""
        if body.profile:
            _check_profile(db, body.profile)
        ids = _selected(db, body, body.only_eligible)
        custom = None
        if body.custom:
            _check_custom(body.custom)
            custom = {"key": "once", "builtin": False, **custom_profiles.build(body.custom),
                      "keep_dynamic_hdr": profiles.keeps_dynamic_hdr(db)}
            body.codec, body.hardware = None, "auto"
        return batch.preview(db, ids, body.profile, body.codec, body.hardware,
                             pool.setting("verified_hw_encoders", []), pool.hb.encoders if pool.hb else [],
                             bool(pool.subtitle_sources(automatic=True)), _track_choice(db, body, ids), custom,
                             settings.ffprobe_path)

    @app.get("/api/batch")
    def batch_plan(profile: str | None = None, library_id: int | None = None):
        if profile:
            _check_profile(db, profile)
        return batch.plan(db, profile, library_id)

    @app.get("/api/jobs/{job_id}")
    def job(job_id: int):
        j = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not j:
            raise HTTPException(404)
        return j

    @app.post("/api/jobs/{job_id}/open")
    def open_file(job_id: int, body: OpenIn):
        """Show a file of this job in Explorer, or play it. The request names the job, never a path."""
        if not opener.available(settings):
            raise HTTPException(409, "the app cannot open windows here; copy the path instead")
        j = db.one("SELECT j.output_path, m.path FROM jobs j JOIN media_files m ON m.id=j.media_id WHERE j.id=?",
                   (job_id,))
        if not j:
            raise HTTPException(404, "job not found")
        path = j["path"] if body.file == "original" else j["output_path"]
        if not path or not os.path.isfile(path):
            raise HTTPException(404, f"this file is not there any more: {path or 'no converted file'}")
        opener.show(path, play=body.how == "player")
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: int):
        if not pool.cancel(job_id):
            raise HTTPException(409, "job cannot be cancelled now (replacement in progress or not found)")
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/skip-subtitle-check")
    def skip_subtitle_check(job_id: int):
        if not pool.skip_check(job_id):
            raise HTTPException(409, "this job is not checking subtitles now")
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/resolve")
    def resolve(job_id: int, inspected: bool = False):
        if not inspected:
            raise HTTPException(409, "check the original, converted file and backups first")
        try:
            pool.resolve_recovery(job_id)
        except (OSError, ValueError, RuntimeError) as e:
            raise HTTPException(409, str(e)) from e
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/retry")
    def retry(job_id: int):
        try:
            jobs.retry(db, job_id)
        except jobs.QueueError as e:
            raise HTTPException(409, str(e)) from e
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/move")
    def move(job_id: int, body: MoveIn):
        if body.priority is not None:
            db.execute("UPDATE jobs SET priority=? WHERE id=?", (body.priority, job_id))
        else:
            try:
                jobs.move(db, job_id, body.before_job_id)
            except jobs.QueueError as e:
                raise HTTPException(409, str(e)) from e
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/approve")
    def approve(job_id: int, keep_original: bool | None = None):
        """Puts the new file in place. The original is deleted, unless ``keep_original`` or the setting
        ``keep_originals`` says that it moves to the recovery folder."""
        j = db.one("SELECT status FROM jobs WHERE id=?", (job_id,))
        if not j or j["status"] != "review_required":
            raise HTTPException(409, "job is not awaiting approval")
        try:
            r = pool.finish_replacement(job_id, None if keep_original is None else
                                        "auto_recovery" if keep_original else "auto_replace")
        except Exception as e:
            if "no longer ready" in str(e):
                raise HTTPException(409, str(e)) from e
            raise HTTPException(500, f"replacement failed: {e}") from e
        return r

    @app.post("/api/jobs/{job_id}/reject")
    def reject(job_id: int):
        if not pool.discard_review(job_id, "rejected"):
            raise HTTPException(409, "job is not awaiting approval")
        return {"ok": True}

    # ---- subtitles ------------------------------------------------------
    @app.get("/api/subtitles")
    def list_subtitles(status: str | None = None, limit: int = Query(500, ge=1, le=2000)):
        return subs.with_progress(
            subtitles.list_subtitles(db, tuple(status.split(",")) if status else (), limit=limit))

    def _my_language(chosen: str | None) -> str:
        return _language(chosen) if chosen else subtitles.my_languages(db)[0]

    @app.get("/api/subtitles/overview")
    def subtitle_overview(group: Literal["picture", "missing", "unchecked", "synced"] | None = None,
                          limit: int = Query(100, ge=1, le=5000), language: str | None = Query(None, max_length=20)):
        """What the scans know about subtitles in one of the user's languages. Reads only the database."""
        jobs_now = db.one("SELECT "
                          "COALESCE(SUM(status IN ('review_required','needs_review','failed')), 0) AS attention, "
                          "COALESCE(SUM(status IN ('queued','syncing','applying')), 0) AS active, "
                          "COALESCE(SUM(status='queued'), 0) AS waiting, "
                          "COALESCE(SUM(status IN ('synced','in_sync','reported','rejected','not_found')), 0) AS done "
                          "FROM subtitles")
        now = subs.with_progress(subtitles.list_subtitles(db, ("syncing", "applying"), limit=1))
        return {**suboverview.overview(db, _my_language(language), group, limit), "jobs": jobs_now,
                "bulk": subs.bulk.progress(), "now": now[0] if now else None}

    @app.post("/api/subtitles/find-all")
    def find_all_subtitles(body: FindAllIn):
        """Looks for a subtitle for every video of the group that was not tried yet."""
        language = _my_language(body.language)
        with _conflict():
            if body.media_ids is not None:
                wanted = set(body.media_ids)
                ids = [i for g in ("picture", "missing") for i in suboverview.ready(db, language, g) if i in wanted]
            elif body.group:
                ids = suboverview.ready(db, language, body.group)
            else:
                raise HTTPException(422, "say which videos")
            if not ids:
                raise LookupError("there is nothing left to look for in this list")
            return {"queued": subs.find_all(ids, language, body.source, body.embed)}

    @app.post("/api/subtitles/sync-all")
    def sync_all_subtitles(body: SyncAllIn | None = None):
        """Compares the unchecked text subtitles in one language with the speech."""
        language = _my_language(body and body.language)
        return subs.enqueue(suboverview.ready(db, language, "unchecked"), language=language)

    @app.post("/api/subtitles/cancel")
    def cancel_subtitles():
        subs.cancel_waiting()
        return {"ok": True}

    def _saved_subtitle(sub_id: int) -> dict:
        row = db.one("SELECT s.*, m.path AS video FROM subtitles s JOIN media_files m ON m.id=s.media_id "
                     "WHERE s.id=?", (sub_id,))
        if not row:
            raise HTTPException(404, "subtitle not found")
        return row

    @app.post("/api/subtitles/{sub_id}/open")
    def open_subtitle_folder(sub_id: int):
        """Show a subtitle file in Explorer. The request names the subtitle, never a path."""
        if not opener.available(settings):
            raise HTTPException(409, "the app cannot open windows here; copy the path instead")
        row = _saved_subtitle(sub_id)
        path = row["output_path"] or row["path"]
        if not path or not os.path.isfile(path):
            raise HTTPException(404, "this subtitle file is not there any more")
        opener.show(path, play=False)
        return {"ok": True}

    @app.post("/api/subtitles/{sub_id}/refresh")
    def refresh_servers(sub_id: int):
        """Ask Plex and Jellyfin to look at the folder of this video again."""
        row = _saved_subtitle(sub_id)
        try:
            asked = hub.refresh_now(row["video"])
        except (ServiceError, secrets.SecretStoreError) as e:
            raise HTTPException(502, str(e)) from None
        if not asked:
            raise HTTPException(409, "Plex is not connected")
        return {"asked": asked}

    @app.put("/api/subtitles/{sub_id}/embed")
    def embed_subtitle(sub_id: int, body: EmbedIn):
        with _conflict():
            subs.set_embed(sub_id, body.embed)
        return {"ok": True}

    @app.get("/api/media/{media_id}/subtitles")
    def media_subtitles(media_id: int):
        if not db.one("SELECT id FROM media_files WHERE id=?", (media_id,)):
            raise HTTPException(404)
        return subs.with_progress(subtitles.list_subtitles(db, media_id=media_id))

    @app.post("/api/media/{media_id}/subtitles/search")
    def find_subtitles(media_id: int, body: FindSubtitlesIn):
        """Asks the chosen subtitle sources. Nothing is downloaded or changed."""
        with _conflict():
            return subs.search(media_id, _language(body.language), body.source)

    @app.post("/api/media/{media_id}/subtitles/add")
    def add_subtitle(media_id: int, body: AddSubtitleIn):
        """Downloads one from the last search, compares it with the speech and saves it next to the video."""
        with _conflict():
            return {"id": subs.add(media_id, _language(body.language), body.number, body.embed)}

    @app.post("/api/media/{media_id}/subtitles/file")
    def add_subtitle_file(media_id: int, body: SubtitleFileIn):
        """Saves a subtitle file of the user's own next to the video. The file itself is sent, not its place."""
        try:
            with _conflict():
                return {"id": subs.add_file(media_id, body.name, base64.b64decode(body.data, validate=True),
                                            _language(body.language), body.forced, body.check, body.embed)}
        except binascii.Error:
            raise HTTPException(400, "the file did not arrive complete") from None
        except (subtitles.SubtitleError, UnusableFile) as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/api/subtitle-sources")
    def subtitle_sources():
        return [{"id": s.id, "name": s.name, "enabled": on, "ready": s.ready, "automatic": s.automatic}
                for s, on in pool.subtitle_order()]

    @app.put("/api/subtitle-sources")
    def order_subtitle_sources(body: list[SourceIn]):
        if sorted(x.id for x in body) != sorted(s.id for s, _ in pool.subtitle_order()):
            raise HTTPException(400, "name every source once")
        _set(db, "subtitle_sources", [x.model_dump() for x in body])
        return subtitle_sources()

    @app.get("/api/integrations/subsource")
    def subsource_status():
        return pool.subsource.status()

    @app.put("/api/integrations/subsource")
    def subsource_key(body: KeyIn):
        """Save the key in the operating system's credential store. Does not contact the site."""
        return _subsource(lambda: pool.subsource.set_key(body.key.get_secret_value().strip()))

    @app.delete("/api/integrations/subsource")
    def subsource_remove():
        return _subsource(pool.subsource.remove_key)

    @app.post("/api/integrations/subsource/check")
    def subsource_check():
        return _subsource(pool.subsource.check)

    def _subsource(action):
        try:
            action()
        except (opensubtitles.ProviderError, secrets.SecretStoreError) as e:
            raise HTTPException(400, str(e)) from None
        return pool.subsource.status()

    @app.post("/api/subtitles/sync")
    def sync_subtitles(body: SubtitleSyncIn):
        return subs.enqueue(_selected(db, body), body.force, _language(body.language) if body.language else None)

    @app.post("/api/subtitles/{sub_id}/approve")
    def approve_subtitle(sub_id: int):
        try:
            return subs.approve(sub_id)
        except LookupError as e:
            raise HTTPException(409, str(e)) from e
        except Exception as e:
            raise HTTPException(500, f"could not apply the subtitle: {e}") from e

    @app.post("/api/subtitles/{sub_id}/retry")
    def retry_subtitle(sub_id: int):
        try:
            subs.retry(sub_id)
        except LookupError as e:
            raise HTTPException(409, str(e)) from e
        return {"ok": True}

    @app.post("/api/subtitles/{sub_id}/reject")
    def reject_subtitle(sub_id: int):
        try:
            subs.reject(sub_id)
        except LookupError as e:
            raise HTTPException(409, str(e)) from e
        return {"ok": True}

    # ---- integrations ---------------------------------------------------
    @app.get("/api/subtitle-languages")
    def subtitle_languages():
        return [{"code": c, "name": n} for c, n in sorted(subtitles.LANGUAGE_NAMES.items(), key=lambda x: x[1])]

    @app.get("/api/integrations/opensubtitles")
    def opensubtitles_status():
        return pool.provider.status()

    @app.put("/api/integrations/opensubtitles")
    def opensubtitles_account(body: AccountIn):
        """Save the account in the operating system's credential store. Does not contact the site."""
        return _provider(lambda p: p.set_account(body.username.strip(), body.password.get_secret_value()))

    @app.delete("/api/integrations/opensubtitles")
    def opensubtitles_remove():
        return _provider(lambda p: p.remove_account())

    @app.post("/api/integrations/opensubtitles/check")
    def opensubtitles_check():
        """Sign in and read the remaining downloads. Uses none of them."""
        return _provider(lambda p: p.check_account())

    def _provider(action):
        try:
            action(pool.provider)
        except (opensubtitles.ProviderError, secrets.SecretStoreError) as e:
            raise HTTPException(400, str(e)) from None
        return pool.provider.status()

    app.include_router(build_router(hub, lambda name, kind, root: create_library(
        LibraryIn(name=name, kind=kind, root_path=root))))

    # ---- web UI ---------------------------------------------------------
    dist = settings.web_dir
    if dist.is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa(full_path: str):
            if full_path.startswith("api/"):
                raise HTTPException(404)
            static = _static_file(dist, full_path)
            if static:
                return FileResponse(static)
            return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})

    return app


def _selected(db: Database, body: EnqueueIn | SubtitleSyncIn, only_eligible: bool = False) -> list[int]:
    """Media ids named directly, plus those matched by series, season or library."""
    ids = list(body.media_ids)
    if body.series or body.library_id:
        where, params = ["missing=0"], []
        for col in ("library_id", "series", "season"):
            val = getattr(body, col)
            if val is not None:
                where.append(f"{col}=?")
                params.append(val)
        if only_eligible:
            where.append("status='eligible'")
        ids += [r["id"] for r in db.query(f"SELECT id FROM media_files WHERE {' AND '.join(where)}", params)]
    if not ids:
        raise HTTPException(400, "nothing selected")
    return ids


def _drives(settings: Settings) -> dict[str, str]:
    """Only the service needs these; otherwise the app sees the user's own drives."""
    return folders.mapped_drives(settings.data_dir) if settings.is_service else {}


def _no_folder(path: str, settings: Settings) -> str:
    path = folders.network_path(path, _drives(settings))
    text = f"This folder was not found, or the app is not allowed to open it: {path}."
    if not settings.is_service:
        return text
    if path.startswith("\\\\"):
        return text + " The app runs in the background with its own Windows account, and the other computer may not " \
                      "let that account in. The service can use your Windows account instead; the steps are in " \
                      "docs\\INSTALL.md."
    if re.match(r"[A-Za-z]:", path):
        return text + " If this drive letter belongs to another computer, the app cannot see it. Enter the network " \
                      "address instead, such as \\\\Server\\Share\\Movies."
    return text


def _set(db: Database, key: str, value) -> None:
    db.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, json.dumps(value)))


def _valid_window(window) -> bool:
    """None (any time), or {"start": "HH:MM", "end": "HH:MM"}."""
    if window is None:
        return True
    if not isinstance(window, dict) or set(window) != {"start", "end"} or window["start"] == window["end"]:
        return False
    return all(isinstance(t, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t) for t in window.values())


def _languages(codes: list[str]) -> str:
    out = []
    for c in codes:
        code = subtitles.parse_language(c.strip())
        if not code:
            raise HTTPException(400, f"unknown subtitle language {c!r}")
        out.append(code)
    return json.dumps(list(dict.fromkeys(out)))


@contextmanager
def _refused():
    """Turn a refusal into an answer the page can show."""
    try:
        yield
    except KeyError:
        raise HTTPException(404, "unknown profile") from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


def _check_profile(db: Database, key: str) -> None:
    try:
        if "@" in key:  # the format is a separate choice, made for one conversion
            raise KeyError(key)
        profiles.get(key, db)
    except KeyError:
        raise HTTPException(400, f"unknown profile {key!r}") from None


def _static_file(dist: Path, requested: str) -> Path | None:
    """Return the requested UI file only if it is a regular file inside ``dist``.

    Absolute, drive-letter, UNC and ``..`` paths are refused before any filesystem
    call: on Windows, ``dist / "C:/x"`` is ``C:/x``, and merely checking a
    ``//host/share`` path makes this machine contact that host.
    """
    if not requested or requested.startswith("/") or any(c in requested for c in ":\\\0"):
        return None
    if ".." in requested.split("/"):
        return None
    from ..paths import is_within
    f = dist / requested
    return f if is_within(f, dist) and f.is_file() else None


@contextmanager
def _conflict():
    try:
        yield
    except LookupError as e:
        raise HTTPException(409, str(e)) from None


def _language(code: str) -> str:
    found = subtitles.parse_language(code.strip())
    if not found:
        raise HTTPException(400, f"unknown language: {code[:20]}")
    return found


def _track_choice(db: Database, body: EnqueueIn, ids: list[int]) -> dict | None:
    """The choice of subtitle tracks to keep. Single tracks can only be chosen for one video."""
    if body.subtitle_tracks != "choose":
        return {"mode": body.subtitle_tracks} if body.subtitle_tracks else None
    if len(ids) != 1 or body.keep_tracks is None:
        raise HTTPException(400, "subtitle tracks can only be chosen for one video at a time")
    m = db.one("SELECT probe_json FROM media_files WHERE id=?", (ids[0],))
    count = len((json.loads((m or {}).get("probe_json") or "null") or {}).get("subtitles") or [])
    if any(not 0 <= i < count for i in body.keep_tracks):
        raise HTTPException(400, "this video does not have that subtitle track")
    return {"mode": "choose", "keep": sorted(set(body.keep_tracks)), "confirmed": body.remove_last}


def _check_own_folders(db: Database, d: dict, settings: Settings, new_root: str | None = None,
                       current: str | None = None) -> None:
    from ..paths import is_within
    """The recovery and work folders get originals and unfinished files, so they must be clear, separate places."""
    roots = [r["root_path"] for r in db.query("SELECT root_path FROM libraries")] + ([new_root] if new_root else [])
    for key, name in (("recovery_path", "recovery"), ("temp_path", "temporary")):
        if not (d.get(key) or "").strip():
            if key in d:
                d[key] = ""
            continue
        path = folders.network_path(d[key].strip(), _drives(settings))
        if not os.path.isabs(path) or ".." in Path(path).parts:
            raise HTTPException(400, f"Enter the {name} folder as a full path, such as D:\\Folder.")
        if any(is_within(root, path) or (root != (new_root or current) and is_within(path, root)) for root in roots):
            raise HTTPException(400, f"The {name} folder cannot be a library folder itself, or contain one.")
        d[key] = str(Path(path))


def _overlaps(a: str, b: str) -> bool:
    from ..paths import is_within
    return is_within(a, b) or is_within(b, a)
