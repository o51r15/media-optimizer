"""Subtitle discovery and audio sync (one background worker, separate from video jobs).

Embedded tracks are never changed: a corrected copy is written as a new sidecar
file. A corrected sidecar replaces the old one through the journaled ``Replacer``,
which always keeps the original in the recovery folder.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import asdict
from pathlib import Path

from . import paths, replace, secrets, subbulk, subfetch
from .db import Database
from .engines import find_executable, subsync
from .engines.verify import _lang
from .providers.base import TEXT_FILES, Candidate, ProviderError, best_first, matching, other_language, save_srt
from .providers.ownfile import OwnFile
from .tracks import in_languages

POLL_SECONDS = 2.0
SIDECAR_CODECS = {".srt": "subrip", ".ass": "ass", ".ssa": "ssa", ".vtt": "webvtt"}
TEXT_CODECS = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text"}
STYLED_CODECS = {"ass", "ssa"}  # Plex often re-encodes the video to show these
ACTIVE = ("queued", "syncing", "applying")
READING = 0.9  # the part of a check that is spent on reading the video, for the progress bar
# A normal request leaves these alone; "force" checks them again.
SETTLED = ("in_sync", "synced", "rejected", "review_required")

# Two-letter codes and names seen in subtitle file names -> ISO 639-2.
_LANGS = {
    "ar": "ara", "bg": "bul", "bs": "bos", "ca": "cat", "cs": "ces", "da": "dan", "de": "deu", "el": "ell",
    "en": "eng", "es": "spa", "et": "est", "eu": "eus", "fa": "fas", "fi": "fin", "fr": "fra", "gl": "glg",
    "he": "heb", "hi": "hin", "hr": "hrv", "hu": "hun", "id": "ind", "is": "isl", "it": "ita", "ja": "jpn",
    "ko": "kor", "lt": "lit", "lv": "lav", "mk": "mkd", "ms": "msa", "nl": "nld", "no": "nor", "nb": "nob",
    "pb": "por", "pl": "pol", "pt": "por", "ro": "ron", "ru": "rus", "sk": "slk", "sl": "slv", "sq": "sqi",
    "sr": "srp", "sv": "swe", "ta": "tam", "te": "tel", "th": "tha", "tr": "tur", "uk": "ukr", "vi": "vie",
    "zh": "zho", "english": "eng", "french": "fra", "german": "deu", "spanish": "spa", "italian": "ita",
    "portuguese": "por", "russian": "rus", "ukrainian": "ukr", "dutch": "nld", "japanese": "jpn",
    "korean": "kor", "chinese": "zho",
}
_LANG3 = set(_LANGS.values())
LANG2 = {v: k for k, v in reversed(_LANGS.items()) if len(k) == 2 and k != "pb"}
LANGUAGE_NAMES = {
    "ara": "Arabic", "bul": "Bulgarian", "bos": "Bosnian", "cat": "Catalan", "ces": "Czech", "dan": "Danish",
    "deu": "German", "ell": "Greek", "eng": "English", "spa": "Spanish", "est": "Estonian", "eus": "Basque",
    "fas": "Persian", "fin": "Finnish", "fra": "French", "glg": "Galician", "heb": "Hebrew", "hin": "Hindi",
    "hrv": "Croatian", "hun": "Hungarian", "ind": "Indonesian", "isl": "Icelandic", "ita": "Italian",
    "jpn": "Japanese", "kor": "Korean", "lit": "Lithuanian", "lav": "Latvian", "mkd": "Macedonian", "msa": "Malay",
    "nld": "Dutch", "nor": "Norwegian", "nob": "Norwegian Bokmål", "por": "Portuguese", "pol": "Polish",
    "ron": "Romanian", "rus": "Russian", "slk": "Slovak", "slv": "Slovenian", "sqi": "Albanian", "srp": "Serbian",
    "swe": "Swedish", "tam": "Tamil", "tel": "Telugu", "tha": "Thai", "tur": "Turkish", "ukr": "Ukrainian",
    "vie": "Vietnamese", "zho": "Chinese",
}


def my_languages(db: Database) -> list[str]:
    """The languages the user wants subtitles in. The first one is the main one."""
    saved = {r["key"]: json.loads(r["value"]) for r in db.query(
        "SELECT key, value FROM settings WHERE key IN ('subtitle_languages', 'subtitle_language')")}
    return saved.get("subtitle_languages") or [saved.get("subtitle_language") or "eng"]  # the second: until version 11


class SubtitleError(RuntimeError):
    pass


def parse_language(token: str) -> str | None:
    t = token.lower().replace("_", "-").split("-")[0]
    code = _LANGS.get(t) or _lang(t)
    return code if code in _LANG3 else None


def match_sidecars(video: str, names: list[str]) -> list[tuple[str, str | None, bool]]:
    """Return (file name, language, forced) for the subtitle files that belong to ``video``."""
    stem = Path(video).stem.lower()
    others = {Path(n).stem.lower() for n in names if paths.is_video(n)} - {stem}
    out = []
    for n in sorted(names):
        base, ext = os.path.splitext(n)
        low = base.lower()
        if ext.lower() not in SIDECAR_CODECS or n.startswith(".") or not f"{low}.".startswith(f"{stem}."):
            continue
        # "Movie.2.en.srt" belongs to "Movie.2.mkv", not "Movie.mkv".
        if any(len(o) > len(stem) and f"{low}.".startswith(f"{o}.") for o in others):
            continue
        tokens = [t for t in base[len(stem):].split(".") if t]
        language = next((c for c in map(parse_language, tokens) if c), None)
        out.append((n, language, any(t.lower() == "forced" for t in tokens)))
    return out


def discover(db: Database, media_id: int, video: str, names: list[str]) -> None:
    """Record the sidecar files and embedded tracks of one video."""
    media = db.one("SELECT probe_json FROM media_files WHERE id=?", (media_id,))
    if not media:
        return
    known = db.query("SELECT * FROM subtitles WHERE media_id=?", (media_id,))
    keep: set[int] = set()

    sidecars = {os.path.normcase(r["path"]): r for r in known if r["kind"] == "sidecar" and r["path"]}
    folder = os.path.dirname(video)
    for name, language, forced in match_sidecars(video, names):
        path = os.path.join(folder, name)
        if not paths.is_within(path, folder):  # a link leading elsewhere
            continue
        try:
            st = os.stat(path)
        except OSError:
            continue
        row = sidecars.get(os.path.normcase(path))
        if row is None:
            db.execute("INSERT OR IGNORE INTO subtitles(media_id,kind,path,language,forced,codec,is_text,size_bytes, "
                       "mtime_ns) VALUES (?,'sidecar',?,?,?,?,1,?,?)",
                       (media_id, path, language, int(forced), SIDECAR_CODECS[Path(name).suffix.lower()],
                        st.st_size, st.st_mtime_ns))
            continue
        keep.add(row["id"])
        if _not_saved(row):
            if row["status"] in ACTIVE:
                continue
            # A different program used the name reserved for a proposed subtitle.
            db.execute("UPDATE subtitles SET path=? WHERE id=?", (f"{path}.{uuid.uuid4().hex}.reserved", row["id"]))
            db.execute("INSERT INTO subtitles(media_id,kind,path,language,forced,codec,is_text,size_bytes,mtime_ns) "
                       "VALUES (?,'sidecar',?,?,?,?,1,?,?)", (media_id, path, language, int(forced),
                       SIDECAR_CODECS[Path(name).suffix.lower()], st.st_size, st.st_mtime_ns))
            continue
        if row["status"] not in ACTIVE and (row["size_bytes"], row["mtime_ns"]) != (st.st_size, st.st_mtime_ns):
            _reset(db, row, "size_bytes=?, mtime_ns=?", (st.st_size, st.st_mtime_ns))

    embedded = {r["stream_index"]: r for r in known if r["kind"] == "embedded"}
    for i, s in enumerate((json.loads(media["probe_json"] or "null") or {}).get("subtitles") or []):
        codec = s.get("codec") or "unknown"
        text = codec in TEXT_CODECS
        language = None if _lang(s.get("language")) == "und" else _lang(s.get("language"))
        title = s.get("title")
        forced = bool(s.get("forced")) or bool(re.search(r"\bforced\b", title or "", re.I))
        status = "found" if text else "image"
        row = embedded.get(i)
        if row is None:
            db.execute("INSERT INTO subtitles(media_id, kind, stream_index, language, forced, codec, title, is_text, "
                       "status) VALUES (?,'embedded',?,?,?,?,?,?,?)",
                       (media_id, i, language, int(forced), codec, title, int(text), status))
            continue
        keep.add(row["id"])
        if row["status"] not in ACTIVE and (row["codec"], row["language"]) != (codec, language):
            _reset(db, row, "codec=?, language=?, forced=?, title=?, is_text=?",
                   (codec, language, int(forced), title, int(text)), status)
    for r in known:
        if _not_saved(r):  # a download request; it has no file yet
            continue
        if r["id"] not in keep and r["status"] not in ACTIVE:
            _discard(r["work_path"])
            db.execute("DELETE FROM subtitles WHERE id=?", (r["id"],))


def _reset(db: Database, row: dict, sets: str, params: tuple, status: str = "found") -> None:
    _discard(row["work_path"])
    db.execute(f"UPDATE subtitles SET {sets}, status=?, offset_s=NULL, scale=NULL, score=NULL, output_path=NULL, "
               "work_path=NULL, preview=NULL, message=NULL, updated_at=datetime('now') WHERE id=?",
               (*params, status, row["id"]))


def _not_saved(row: dict) -> bool:
    """A subtitle to be downloaded, or waiting for approval, that is not next to the video yet."""
    return bool(row["origin"]) and row["size_bytes"] is None


def _discard(path: str | None) -> None:
    if path:
        Path(path).unlink(missing_ok=True)


def choose_audio(tracks: list[dict], language: str | None) -> int | None:
    """Pick the audio to compare with: the subtitle's own language, else the default track."""
    usable = [i for i, t in enumerate(tracks) if not re.search(r"comment|descri", t.get("title") or "", re.I)]
    usable = usable or list(range(len(tracks)))
    same = [i for i in usable if language and _lang(tracks[i].get("language")) == language]
    default = [i for i in usable if tracks[i].get("default")]
    return next(iter(same + default + usable), None)


class SubtitleWorker:
    def __init__(self, db: Database, data_dir: Path, pool, ffmpeg_path: str | None = None):
        self.db, self.pool, self.ffmpeg_path = db, pool, ffmpeg_path
        self.work_dir = Path(data_dir) / "work" / "subtitles"
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self._stop = threading.Event()
        self._search_lock = threading.Lock()
        self._found: OrderedDict[tuple[int, str], list[Candidate]] = OrderedDict()  # the last searches
        self.bulk = subbulk.Bulk(db, pool)
        self._now: dict | None = None  # how far the video is that is being checked
        self._proc = None
        self._thread: threading.Thread | None = None

    # ---- lifecycle -----------------------------------------------------
    def start(self) -> None:
        """Call after the pool has started: it finishes interrupted replacements first."""
        self.db.execute("UPDATE subtitles SET status='queued' WHERE status='syncing'")
        for row in self.db.query("SELECT * FROM subtitles WHERE status='applying'"):
            work, dest = row["work_path"], row["output_path"]
            try:
                if work and dest and os.path.isfile(work) and os.path.isfile(dest) and (
                        replace.sha256_file(work) == replace.sha256_file(dest)):
                    fields = {}
                    if row["kind"] == "sidecar" and Path(dest) == Path(row["path"]):
                        st = os.stat(dest)
                        fields.update(size_bytes=st.st_size, mtime_ns=st.st_mtime_ns)
                    self._set(row["id"], status="synced", work_path=None,
                              message="Recovered a completed subtitle save", **fields)
                    try:
                        if Path(work) != Path(dest):
                            _discard(work)
                    except OSError as e:
                        self.db.event("warning", "subtitles", f"Check leftover work file {work}: {e}")
                    continue
            except OSError:
                pass  # A share can disappear after the existence checks.
            self._set(row["id"], status="needs_review",
                      message="Interrupted subtitle save. Inspect the files before trying again.")
        self._thread = threading.Thread(target=self._loop, daemon=True, name="worker-subtitles")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc:
            proc.terminate()
        if self._thread:
            self._thread.join(timeout=10)

    def _register(self, proc) -> None:
        self._proc = proc
        if proc and self._stop.is_set():
            proc.terminate()

    def _loop(self) -> None:
        while not self._stop.is_set():
            if self.pool.paused.is_set() or not self.run_next():
                self._stop.wait(POLL_SECONDS)

    # ---- queue ---------------------------------------------------------
    def enqueue(self, media_ids: list[int], force: bool = False, language: str | None = None) -> dict:
        """Compares the tracks in the user's languages, or without a language, with the speech.

        ``language``: only compare the tracks in this one, and look for nothing new."""
        mine = [language] if language else my_languages(self.db)
        queued = skipped = 0
        for mid in dict.fromkeys(media_ids):
            if not language:
                self._request_missing(mid)
            for r in self.db.query("SELECT * FROM subtitles WHERE media_id=? AND is_text=1", (mid,)):
                if subbulk.is_bulk(r):
                    continue
                if _not_saved(r):
                    if language:
                        continue
                elif not in_languages(r["language"], mine):
                    continue
                if r["status"] in ACTIVE or (r["status"] in SETTLED and not force):
                    skipped += 1
                    continue
                _reset(self.db, r, "cue_count=NULL", (), "queued")
                queued += 1
        return {"queued": queued, "skipped": skipped}

    def retry(self, sub_id: int) -> None:
        with self.db.tx():
            row = self.db.one("SELECT * FROM subtitles WHERE id=?", (sub_id,))
            if not row or row["status"] not in ("needs_review", "failed"):
                raise LookupError("subtitle is not available for retry")
            if row["work_path"] or (_not_saved(row) and row["origin"] == OwnFile.id):
                raise LookupError("inspect the previous file before adding it again")
            if subbulk.is_bulk(row):
                # A retry belongs to this row alone, not to the old bulk search.
                self._set(sub_id, request=json.dumps([{"retry_source": json.loads(row["request"])["source"]}]))
            _reset(self.db, row, "cue_count=NULL", (), "queued")

    def find_all(self, media_ids: list[int], language: str, source: str | None, embed: bool) -> int:
        """Look for a subtitle for each video, one after the other, and save those that match the speech."""
        blank = Candidate(0, "", False, False, 0, 0.0)
        rows = []
        for mid in dict.fromkeys(media_ids):
            media, _ = self._media(mid)
            rows.append((mid, self._free_name(media, language, blank)))
        return self.bulk.start(rows, language, source, embed)

    def cancel_waiting(self) -> None:
        """Drop the waiting checks and the rest of a search for many videos. Single requests stay."""
        self.bulk.stop("You stopped it.")
        self.db.execute("UPDATE subtitles SET status='found' WHERE status='queued' AND request IS NULL")

    def _request_missing(self, media_id: int) -> None:
        """Add a row for each wanted language that has no text subtitle."""
        media = self.db.one("SELECT * FROM media_files WHERE id=?", (media_id,))
        if not media:
            return
        lib = self.db.one("SELECT * FROM libraries WHERE id=?", (media["library_id"],))
        rows = self.db.query("SELECT * FROM subtitles WHERE media_id=?", (media_id,))
        present = [(r["language"], bool(r["forced"])) for r in rows if r["is_text"] and not _not_saved(r)]
        missing = subfetch.missing_languages(lib, present)
        for r in rows:
            if _not_saved(r) and not r["request"] and r["language"] not in missing and r["status"] not in ACTIVE:
                _discard(r["work_path"])  # no longer wanted
                self.db.execute("DELETE FROM subtitles WHERE id=?", (r["id"],))
        stem = os.path.splitext(media["path"])[0]
        for language in missing:
            self.db.execute("INSERT OR IGNORE INTO subtitles(media_id, kind, path, language, codec, is_text, origin) "
                            "VALUES (?,'sidecar',?,?,'subrip',1,'opensubtitles')",
                            (media_id, f"{stem}.{LANG2.get(language, language)}.srt", language))

    def run_next(self) -> bool:
        """Sync every queued subtitle of one video. Returns False when nothing is queued."""
        with self.db.tx():  # so nothing is taken out of the queue in between
            first = self.db.one("SELECT media_id FROM subtitles WHERE status='queued' "
                                f"ORDER BY COALESCE({subbulk.MARK}, 0), updated_at, id LIMIT 1")  # single ones first
            if not first:
                return False
            media = self.db.one("SELECT * FROM media_files WHERE id=?", (first["media_id"],))
            rows = self.db.query("SELECT * FROM subtitles WHERE media_id=? AND status='queued'", (media["id"],))
            for r in rows:
                self._set(r["id"], status="syncing")
        bulk = [(r, {}) for r in map(dict, rows) if subbulk.is_bulk(r)]
        tmp = self.work_dir / f"media-{media['id']}"
        try:
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir(parents=True, exist_ok=True)
            self._now = {"media_id": media["id"], "part": None, "eta_s": None, "step": "starting"}
            self._process(media, rows, tmp, {r["id"]: problems for r, problems in bulk})
        except Exception as e:
            for r in rows:
                self._fail(r["id"], e)
        finally:
            self._now = None
            shutil.rmtree(tmp, ignore_errors=True)
            for r, problems in bulk:
                self.bulk.finished(r, problems)
            if not self._stop.is_set():  # otherwise it is checked again at the next start
                for r in rows:
                    if r["origin"] == OwnFile.id and r["request"]:
                        _discard(json.loads(r["request"])[0]["file_id"])
        return True

    def with_progress(self, rows: list[dict]) -> list[dict]:
        """Add ``progress`` to subtitles being worked on: the part done (None if unknown), time left and the step."""
        now = self._now
        for r in rows:
            busy = now and r["media_id"] == now["media_id"] and r["status"] in ("syncing", "applying")
            r["progress"] = {k: now[k] for k in ("part", "eta_s", "step")} if busy else None
        return rows

    def _process(self, media: dict, rows: list[dict], tmp: Path, bulk: dict[int, dict]) -> None:
        lib = self.db.one("SELECT * FROM libraries WHERE id=?", (media["library_id"],))
        # Search before reading the whole video: there may be nothing to compare.
        if bulk:
            self._now = {"media_id": media["id"], "part": None, "eta_s": None, "step": "searching"}
        rows = [r for r in rows if (r["id"] not in bulk and not subbulk.is_retry(r))
                or self._search_for(media, lib, r)]
        if not rows:
            return
        ffmpeg = find_executable("ffmpeg", self.ffmpeg_path)
        if not ffmpeg:
            raise SubtitleError("ffmpeg not found")
        tracks = (json.loads(media["probe_json"] or "null") or {}).get("audio") or []
        audio_for = {r["id"]: choose_audio(tracks, r["language"]) for r in rows}
        if None in audio_for.values():
            raise SubtitleError("the video has no audio to compare with")
        wavs = {i: tmp / f"audio-{i}.wav" for i in set(audio_for.values())}
        if not replace.free_space_ok(str(tmp), int((media["duration_s"] or 0) * 32000 * len(wavs))):
            raise SubtitleError("not enough free space in the app's work folder")
        embedded = {r["stream_index"]: tmp / f"sub-{r['id']}.srt" for r in rows if r["kind"] == "embedded"}
        begun, length = time.monotonic(), media["duration_s"] or 0

        def reading(position: float) -> None:
            part = min(1.0, position / length) if length else None
            took = time.monotonic() - begun
            self._now = {"media_id": media["id"], "step": "reading", "part": None if part is None else READING * part,
                         "eta_s": round(took / part * (1 - part)) if part and part > 0.01 and took > 5 else None}
        # Holding the lock stops a finished conversion replacing the video while it is being read.
        with self.pool.media_lock(media["id"]):
            begun = time.monotonic()
            reading(0)
            paths.ensure_within(media["path"], lib["root_path"])
            subsync.extract(ffmpeg, media["path"], wavs, embedded, self._register,
                            progress=reading, check=self._check_stop)
        vad = self.pool.setting("subtitle_vad", subsync.DEFAULT_VAD)
        budget = subfetch.Budget(self.pool.provider.max_candidates)
        for n, r in enumerate(rows):
            self._now = {"media_id": media["id"], "step": "comparing", "eta_s": None,
                         "part": READING + (1 - READING) * n / len(rows)}
            try:
                if _not_saved(r) and r["request"]:
                    self._add_one(media, lib, r, wavs[audio_for[r["id"]]], tmp, ffmpeg, vad, bulk.get(r["id"], {}))
                    continue
                if _not_saved(r):
                    self._download_one(media, lib, r, wavs[audio_for[r["id"]]], tmp, ffmpeg, vad, budget)
                    continue
                self._sync_one(media, lib, r, wavs[audio_for[r["id"]]], tmp, ffmpeg, vad)
            except Exception as e:
                self._fail(r["id"], e)

    def _sync_one(self, media: dict, lib: dict, row: dict, wav: Path, tmp: Path, ffmpeg: str, vad: str) -> None:
        suffix = Path(row["path"]).suffix if row["kind"] == "sidecar" else ".srt"
        source = tmp / f"sub-{row['id']}{suffix.lower()}"
        if row["kind"] == "sidecar":
            paths.ensure_within(row["path"], lib["root_path"])
            st = os.stat(row["path"])
            shutil.copyfile(row["path"], source)
            self._set(row["id"], size_bytes=st.st_size, mtime_ns=st.st_mtime_ns)
        out = tmp / f"out-{row['id']}{suffix.lower()}"
        r = subsync.sync(wav, source, out, ffmpeg, vad, self._register)
        verdict, message = subsync.judge(r)
        self._set(row["id"], offset_s=r.offset_s, scale=r.scale, score=r.score, cue_count=r.cues,
                  preview=json.dumps(r.preview), engine_version=f"ffsubsync {subsync.version()}")

        if verdict == "in_sync" and row["kind"] == "embedded" and row["codec"] in STYLED_CODECS:
            # Timing is fine, but a plain SRT copy lets Plex show it without re-encoding the video.
            shutil.copyfile(source, out)
            verdict, message = "copy", "already in sync; plain SRT copy for Plex"
        if verdict in ("in_sync", "needs_review"):
            self._set(row["id"], status=verdict, message=message)
            return
        mode = lib["protection_mode"]
        if mode == "dry_run":
            self._set(row["id"], status="reported", message=f"dry run, nothing written: {message}")
            return
        kept = self.work_dir / f"{row['id']}{suffix}"
        shutil.copyfile(out, kept)
        if mode == "manual_approval":
            self._set(row["id"], status="review_required", work_path=str(kept), message=message)
            return
        self._set(row["id"], status="applying", work_path=str(kept), message=message)
        self._apply(row["id"], media, lib)

    def _check_stop(self) -> None:
        if self._stop.is_set():
            raise SubtitleError("the app is stopping")

    def _download_one(self, media: dict, lib: dict, row: dict, wav: Path, tmp: Path, ffmpeg: str, vad: str,
                      budget) -> None:
        sources = self.pool.subtitle_sources(automatic=True)
        if not sources:
            raise SubtitleError("no subtitle site is set up and switched on (see Settings)")
        try:
            pick = subfetch.find_match(sources, media, lib, row["language"], wav, tmp, ffmpeg, vad, budget,
                                       self._register, self._check_stop)
        except subfetch.NoMatch as e:
            self._check_stop()
            self._set(row["id"], status="needs_review", message=str(e)[:2000])
            return
        r, message = pick.result, f"downloaded from {pick.source.name}: {pick.release} ({pick.message})"
        self._set(row["id"], offset_s=r.offset_s, scale=r.scale, score=r.score, cue_count=r.cues,
                  preview=json.dumps(r.preview), engine_version=f"ffsubsync {subsync.version()}",
                  origin=pick.source.id)
        mode = lib["protection_mode"]
        if mode == "dry_run":
            self._set(row["id"], status="reported", message=f"dry run, nothing written: {message}")
            return
        kept = self.work_dir / f"{row['id']}.srt"
        shutil.copyfile(pick.file, kept)
        if mode == "manual_approval":
            self._set(row["id"], status="review_required", work_path=str(kept), message=message)
            return
        self._set(row["id"], status="applying", work_path=str(kept), message=message)
        self._apply(row["id"], media, lib)

    # ---- chosen by the user ----------------------------------------------
    def search(self, media_id: int, language: str, source: str | None = None) -> dict:
        """Ask one source, or all that are on. Nothing is downloaded."""
        media, lib = self._media(media_id)
        query, found, problems = subfetch.query_for(media, lib, language, everything=True), [], []
        sources = [s for s in self.pool.subtitle_sources() if source in (None, s.id)]
        if not sources:
            raise LookupError("no subtitle source is set up and switched on (see Settings)")
        for s in sources:
            try:
                for n, c in enumerate(s.search(query), 1):
                    found.append(c)
                    if n >= 50:
                        break
            except (ProviderError, OSError, secrets.SecretStoreError) as e:
                problems.append({"source": s.name, "message": str(e)})
        found = best_first(found, query, bool(lib["allow_hearing_impaired"]))
        with self._search_lock:
            self._found[media_id, language] = found
            self._found.move_to_end((media_id, language))
            while len(self._found) > 20:
                self._found.popitem(last=False)
        names = {s.id: s.name for s in sources}
        fits = matching(found, query)


        def other(c: Candidate) -> str | None:
            code = other_language(query, c.release)
            return LANGUAGE_NAMES.get(code, code) if code else None
        return {"problems": problems, "candidates": [
            {"number": n, "source": c.source, "source_name": names[c.source], "release": c.release,
             "exact": c.hash_match, "downloads": c.downloads, "rating": round(c.rating, 1),
             "hearing_impaired": c.hearing_impaired, "forced": c.forced, "matches": fits[n],
             "language": LANGUAGE_NAMES.get(c.language, c.language) if c.extra.get("tagged", True) else None,
             "other_language": other(c)} for n, c in enumerate(found)]}

    def _media(self, media_id: int) -> tuple[dict, dict]:
        media = self.db.one("SELECT * FROM media_files WHERE id=? AND missing=0", (media_id,))
        if not media:
            raise LookupError("this video is no longer there")
        return media, self.db.one("SELECT * FROM libraries WHERE id=?", (media["library_id"],))

    def add(self, media_id: int, language: str, number: int | None, embed: bool) -> int:
        """Get a subtitle from the last search: the chosen one first, then the next best ones if it does not fit."""
        media, _ = self._media(media_id)
        with self._search_lock:
            found = self._found.get((media_id, language))
        if not found or (number is not None and not 0 <= number < len(found)):
            raise LookupError("search again first")
        offers = [] if number is None else [found[number]]
        if not (offers and offers[0].forced):  # a forced subtitle is no substitute for a full one, or the reverse
            offers += [c for c in found if not c.forced and c not in offers]
        if not offers:
            raise LookupError("only forced subtitles were found; choose one from the list")
        return self._request(media, language, offers[:self.pool.provider.max_candidates], embed)

    def _request(self, media: dict, language: str, offers: list[Candidate], embed: bool, status: str = "queued") -> int:
        media_id, wanted = media["id"], json.dumps([asdict(c) for c in offers])
        with self.db.tx():
            for r in self.db.query("SELECT * FROM subtitles WHERE media_id=? AND language=? AND kind='sidecar'",
                                   (media_id, language)):
                if not _not_saved(r):
                    continue
                if r["status"] in ACTIVE:
                    raise LookupError("a subtitle in this language is already being looked for")
                _discard(r["work_path"])
                self.db.execute("DELETE FROM subtitles WHERE id=?", (r["id"],))
            return self.db.execute(
                "INSERT INTO subtitles(media_id, kind, path, language, forced, codec, is_text, origin, status, "
                "request, embed) VALUES (?,'sidecar',?,?,?,'subrip',1,?,?,?,?)",
                (media_id, self._free_name(media, language, offers[0]), language, int(offers[0].forced),
                 offers[0].source, status, wanted, int(embed))).lastrowid

    def add_file(self, media_id: int, name: str, data: bytes, language: str, forced: bool, check: bool,
                 embed: bool) -> int:
        """Add a subtitle file of the user's own. It is compared with the speech, or else saved as it is."""
        media, lib = self._media(media_id)
        name = re.split(r"[\\/]", name)[-1]
        extension = os.path.splitext(name)[1].lower()
        if extension not in TEXT_FILES:
            raise SubtitleError(f"this kind of file cannot be added. Choose a text subtitle: {', '.join(TEXT_FILES)}")
        if not check and lib["protection_mode"] == "dry_run":
            raise LookupError("this library only does test runs, so nothing can be saved in it")
        file = save_srt(data, extension, language, self.work_dir / f"own-{uuid.uuid4().hex}.srt")
        c = Candidate(str(file), name, True, True, 0, 0.0, OwnFile.id, language, forced=forced)
        try:
            sub_id = self._request(media, language, [c], embed, "queued" if check else "applying")
        except Exception:
            _discard(str(file))
            raise
        if check:
            return sub_id
        try:
            path = self.db.one("SELECT path FROM subtitles WHERE id=?", (sub_id,))["path"]
            self._set(sub_id, work_path=str(file), cue_count=len(subsync.load_subs(file)),
                      message=f"Saved as {os.path.basename(path)}, from {OwnFile.name}: {name}. "
                              "It was added without comparing it with the speech.")
            self._apply(sub_id, media, lib)
        except Exception as e:
            self._fail(sub_id, e)
            raise
        self.pool.on_added(path)
        return sub_id

    def _free_name(self, media: dict, language: str, c: Candidate, own: int = 0) -> str:
        """``Movie.en.srt``, which Plex lists with its language. Never an existing file."""
        stem = os.path.splitext(media["path"])[0]
        kind = ".forced" if c.forced else ".sdh" if c.hearing_impaired else ""
        end = f"{LANG2.get(language, language)}{kind}.srt"
        taken = {os.path.normcase(r["path"]) for r in self.db.query(
            "SELECT path FROM subtitles WHERE media_id=? AND kind='sidecar' AND id<>?", (media["id"], own))}
        for extra in ("", ".added", *(f".added{n}" for n in range(2, 100))):
            path = f"{stem}{extra}.{end}"
            if os.path.normcase(path) not in taken and not os.path.exists(path):
                return path
        raise SubtitleError("there are too many subtitles next to this video")

    def _search_for(self, media: dict, lib: dict, row: dict) -> bool:
        """Put the candidates into ``row``. False if there are none."""
        found, problems = self.bulk.search(row, media, lib, self.pool.provider.max_candidates)
        row["request"] = json.dumps(found)
        if not found:
            name = LANGUAGE_NAMES.get(row["language"], row["language"])
            self._set(row["id"], status="failed" if problems else "not_found",
                      message="; ".join(problems) or f"No {name} text subtitle was found online.")
        return bool(found)

    def _add_one(self, media: dict, lib: dict, row: dict, wav: Path, tmp: Path, ffmpeg: str, vad: str,
                 problems: dict[str, str]) -> None:
        sources = {s.id: s for s in (*self.pool.subtitle_sources(), OwnFile())}
        offers = [(sources[c.source], c) for c in (Candidate(**x) for x in json.loads(row["request"]))
                  if c.source in sources]
        try:
            pick = subfetch.first_match(offers, list(dict.fromkeys(s.name for s, _ in offers)), problems, wav, tmp,
                                        ffmpeg, vad, subfetch.Budget(self.pool.provider.max_candidates), self._register,
                                        self._check_stop)
        except subfetch.NoMatch as e:
            self._check_stop()
            text = str(e)
            if row["origin"] == OwnFile.id:
                text = f"Your file was not added: {text.partition('Tried 1: ')[2] or text}. If you are sure it is " \
                       "the right one, add it again without the timing check."
            self._set(row["id"], status="needs_review", message=(text[0].upper() + text[1:])[:2000])
            return
        r, c = pick.result, pick.candidate
        if pick.verdict == "in_sync":
            fit = "It already matches the speech."
        elif pick.verdict == "unchecked":
            fit = "It has too few lines to compare with the speech, so check it yourself."
        elif abs(r.scale - 1) < 0.0005:
            fit = f"It matches the speech after moving it {abs(r.offset_s):.1f} s " \
                  f"{'later' if r.offset_s > 0 else 'earlier'}."
        else:
            fit = "It matches the speech after correcting its speed."
        path = self._free_name(media, row["language"], c, row["id"])
        about = f"from {pick.source.name}: {pick.release}. {fit}" + "".join(f"\n{w}" for w in pick.warnings)
        self._set(row["id"], offset_s=r.offset_s, scale=r.scale, score=r.score, cue_count=r.cues, path=path,
                  origin=pick.source.id, forced=int(c.forced), preview=json.dumps(r.preview),
                  request=json.dumps([asdict(c)]),
                  engine_version=f"ffsubsync {subsync.version()}")
        if lib["protection_mode"] == "dry_run":
            self._set(row["id"], status="reported",
                      message=f"Found {about} This library only does test runs, so nothing was saved.")
            return
        kept = self.work_dir / f"{row['id']}.srt"
        shutil.copyfile(pick.file, kept)
        # Pressing the button was the approval: this only adds a file, and never replaces one.
        self._set(row["id"], status="applying", work_path=str(kept),
                  message=f"Saved as {os.path.basename(path)}, {about}")
        self._apply(row["id"], media, lib)
        self.pool.on_added(path)

    # ---- applying ------------------------------------------------------
    def set_embed(self, sub_id: int, embed: bool) -> None:
        """Whether a subtitle file next to the video also becomes a track at the next conversion to MKV."""
        if not self.db.execute("UPDATE subtitles SET embed=? WHERE id=? AND kind='sidecar' AND is_text=1 "
                               "AND size_bytes IS NOT NULL", (int(embed), sub_id)).rowcount:
            raise LookupError("this subtitle file is not there any more")

    def approve(self, sub_id: int) -> dict:
        if self.db.execute("UPDATE subtitles SET status='applying' WHERE id=? AND status='review_required'",
                           (sub_id,)).rowcount != 1:
            raise LookupError("subtitle is not awaiting approval")
        row = self.db.one("SELECT * FROM subtitles WHERE id=?", (sub_id,))
        media = self.db.one("SELECT * FROM media_files WHERE id=?", (row["media_id"],))
        lib = self.db.one("SELECT * FROM libraries WHERE id=?", (media["library_id"],))
        try:
            self._apply(sub_id, media, lib)
        except Exception as e:
            self._fail(sub_id, e)
            raise
        return self.db.one("SELECT * FROM subtitles WHERE id=?", (sub_id,))

    def reject(self, sub_id: int) -> None:
        with self.db.tx():
            row = self.db.one("SELECT * FROM subtitles WHERE id=?", (sub_id,))
            if not row or row["status"] not in ("review_required", "needs_review"):
                raise LookupError("subtitle is not awaiting a decision")
            self._set(sub_id, status="rejected", work_path=None, message="left unchanged")
        _discard(row["work_path"])

    def _apply(self, sub_id: int, media: dict, lib: dict) -> None:
        with self.pool.media_lock(media["id"]):
            current, lib = self._media(media["id"])
            if current["path"] != media["path"]:
                raise SubtitleError("the video has moved, check the subtitle again")
            paths.ensure_within(current["path"], lib["root_path"])
            self._apply_locked(sub_id, current, lib)

    def _apply_locked(self, sub_id: int, media: dict, lib: dict) -> None:
        row = self.db.one("SELECT * FROM subtitles WHERE id=?", (sub_id,))
        work, message = row["work_path"], row["message"]
        if not work or not os.path.exists(work):
            raise SubtitleError("the corrected subtitle is missing; sync it again")
        if _not_saved(row):
            target = os.path.join(os.path.dirname(media["path"]), os.path.basename(row["path"]))
            if target.endswith(".reserved"):
                blank = Candidate(0, "", False, False, 0, 0.0, forced=bool(row["forced"]))
                target = self._free_name(media, row["language"] or "und", blank, row["id"])
            paths.ensure_within(target, lib["root_path"])
            self._set(sub_id, path=target, output_path=target)
            _place(work, target)
            st = os.stat(target)
            self._set(sub_id, size_bytes=st.st_size, mtime_ns=st.st_mtime_ns)
            if not row["request"]:
                message += "; saved as a new file"
        elif row["kind"] == "sidecar" and lib["protection_mode"] != "separate_output":
            paths.ensure_within(row["path"], lib["root_path"])
            # job_id 0: this journal entry does not belong to a video job.
            done = self.pool.replacer.replace(0, row["path"], work, "auto_recovery", row["size_bytes"],
                                              row["mtime_ns"], lib["recovery_path"], lib["root_path"],
                                              subtitle_id=sub_id, on_commit=self.pool._record_replacement)
            target = done["final"]
            st = os.stat(target)
            self._set(sub_id, size_bytes=st.st_size, mtime_ns=st.st_mtime_ns)
            message += f"; original kept at {done['recovery_copy']}"
        else:
            target = self._new_sidecar(row, media)
            paths.ensure_within(target, lib["root_path"])
            self._set(sub_id, output_path=target)
            _place(work, target)
            message += "; saved as a new file"
        self._set(sub_id, status="synced", output_path=target, work_path=None, message=message)
        _discard(work)
        self.db.event("info", "subtitles", f"{os.path.basename(target)}: {message}".replace("\n", " "))

    @staticmethod
    def _new_sidecar(row: dict, media: dict) -> str:
        if row["kind"] == "sidecar":
            p = Path(row["path"])
            folder, stem, ext, names = p.parent, p.stem, p.suffix, []
        else:
            v = Path(media["path"])
            stem = ".".join([v.stem, *([LANG2.get(row["language"], row["language"])] if row["language"] else []),
                             *(["forced"] if row["forced"] else [])])
            folder, ext, names = v.parent, ".srt", [f"{stem}.srt"]
        names += [f"{stem}.synced{ext}"] + [f"{stem}.synced-{n}{ext}" for n in range(2, 100)]
        return str(next(folder / n for n in names if not (folder / n).exists()))

    # ---- helpers -------------------------------------------------------
    def _set(self, sub_id: int, **fields) -> None:
        sets = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE subtitles SET {sets}, updated_at=datetime('now') WHERE id=?",
                        (*fields.values(), sub_id))

    def _fail(self, sub_id: int, error: Exception) -> None:
        row = self.db.one("SELECT status FROM subtitles WHERE id=?", (sub_id,))
        if not row or row["status"] == "synced":
            return
        if row["status"] == "applying":
            self._set(sub_id, status="needs_review", message=f"Check the files before retrying: {error}"[:1000])
            return
        if self._stop.is_set():  # shutting down: try again next time
            self._set(sub_id, status="queued")
            return
        row = self.db.one("SELECT work_path FROM subtitles WHERE id=?", (sub_id,))
        _discard(row["work_path"] if row else None)
        self._set(sub_id, status="failed", work_path=None, message=str(error)[:1000])
        self.db.event("error", "subtitles", f"Subtitle {sub_id} failed: {error}")


def _place(source: str, target: str) -> None:
    """Write a new file through a verified hidden copy; never overwrites."""
    staged = replace.Replacer.hidden(f"{target}.{uuid.uuid4().hex}", "staged")
    try:
        replace.verified_copy(source, staged)
        replace.publish(staged, target)
    finally:
        Path(staged).unlink(missing_ok=True)


def list_subtitles(db: Database, statuses: tuple[str, ...] = (), media_id: int | None = None,
                   limit: int = 500) -> list[dict]:
    where, params = ["1=1"], []
    if statuses:
        where.append(f"s.status IN ({','.join('?' * len(statuses))})")
        params += statuses
    if media_id is not None:
        where.append("s.media_id=?")
        params.append(media_id)
    rows = db.query(
        "SELECT s.*, m.title AS media_title, m.year, m.series, m.season, m.episode, m.path AS media_path "
        f"FROM subtitles s JOIN media_files m ON m.id=s.media_id WHERE {' AND '.join(where)} "
        "ORDER BY CASE s.status WHEN 'review_required' THEN 0 WHEN 'needs_review' THEN 1 WHEN 'failed' THEN 2 "
        "WHEN 'syncing' THEN 3 WHEN 'applying' THEN 3 WHEN 'queued' THEN 4 ELSE 5 END, s.updated_at DESC, s.id "
        "LIMIT ?", (*params, limit))
    for r in rows:
        r["preview"] = json.loads(r["preview"] or "[]")
        r.pop("work_path")
        asked = json.loads(r.pop("request") or "[]")  # a bulk search only notes its source until it has results
        tried = [c.get("release") for c in asked if isinstance(c, dict)] if isinstance(asked, list) else []
        # The message names the one that was taken; it may not be the first that was tried.
        r["release"] = max((x for x in tried if x and x in (r["message"] or "")), key=len, default=None) \
            if r["output_path"] else None
    return rows
