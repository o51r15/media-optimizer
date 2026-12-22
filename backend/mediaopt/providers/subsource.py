"""SubSource.net API client (v1).

Written from the official documentation at https://subsource.net/api-docs (read 2026-12-16).
Each user makes a free key in their own account there. Free keys allow 60 requests a minute and
7,200 a day. Downloads are ZIP files. That page lists the names of the languages, but how they are
spelled in requests only for English and Spanish. So languages with an unusual name there are asked
for without a filter and picked from the answer.
"""

from __future__ import annotations

import io
import json
import re
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx

from .. import __version__, secrets
from ..db import Database
from .base import (
    MAX_SUBTITLE_BYTES,
    TEXT_FILES,
    Candidate,
    LoginFailed,
    NotConfigured,
    ProviderError,
    Query,
    UnusableFile,
    release_score,
    save_srt,
)
from .opensubtitles import _plain, external_ids

SERVICE = "SubSource"
BASE = "https://api.subsource.net/api/v1"
MIN_INTERVAL_S = 1.0  # 60 requests a minute
_SPECIAL = {
    "por": {"portuguese", "brazillianportuguese", "brazilianportuguese"},
    "fas": {"farsipersian", "persian", "farsi"},
    "zho": {"chinese", "chinesesimplified", "chinesetraditional"},
    "nob": {"norwegian"}, "glg": {"gaelician", "galician"},
}


def _number(value) -> int:
    try:
        return max(0, int(value))
    except (ValueError, TypeError, OverflowError):
        return 0


def _letters(text) -> str:
    return re.sub(r"[^a-z]", "", str(text or "").lower())


class SubSource:
    id, name, automatic, warning = "subsource", SERVICE, True, ""

    def __init__(self, db: Database, cache_dir: Path, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        self.db, self.cache_dir, self._sleep, self._clock = db, Path(cache_dir), sleep, clock
        self._http = httpx.Client(timeout=30, transport=transport, follow_redirects=False, trust_env=False)
        self._lock, self._last = threading.RLock(), float("-inf")

    # ---- key -------------------------------------------------------------
    def status(self) -> dict:
        try:
            key, error = bool(secrets.get_secret(SERVICE, "api-key")), None
        except secrets.SecretStoreError as e:
            key, error = False, str(e)
        refused = bool(self.db.one("SELECT 1 FROM settings WHERE key='subsource_refused'"))
        return {"key_set": key, "refused": refused, "ready": key and not refused, "error": error}

    @property
    def ready(self) -> bool:
        return self.status()["ready"]

    def set_key(self, key: str) -> None:
        secrets.set_secret(SERVICE, "api-key", key)
        self._forget_refusal()

    def remove_key(self) -> None:
        secrets.delete_secret(SERVICE, "api-key")
        self._forget_refusal()

    def _forget_refusal(self) -> None:
        self.db.execute("DELETE FROM settings WHERE key='subsource_refused'")

    def check(self) -> None:
        """One small search, to see whether the key works."""
        self._get("/movies/search", {"searchType": "imdb", "imdb": "tt0133093"})
        self._forget_refusal()

    # ---- requests --------------------------------------------------------
    def _get(self, path: str, params: dict | None = None, raw: bool = False):
        with self._lock:
            key = secrets.get_secret(SERVICE, "api-key")
            if not key:
                raise NotConfigured("no SubSource key is set up")
            headers = {"X-API-Key": key, "User-Agent": f"MediaOptimizer v{__version__}"}
            data = b""
            for attempt in (0, 1):
                wait = self._last + MIN_INTERVAL_S - self._clock()
                if wait > 0:
                    self._sleep(min(wait, MIN_INTERVAL_S))
                self._last = self._clock()
                try:
                    # Redirects are not followed, so the key only ever goes to this address.
                    with self._http.stream("GET", BASE + path, params=params, headers=headers) as r:
                        if attempt == 0 and (r.status_code == 429 or r.status_code >= 500):
                            again = r.headers.get("retry-after", "")
                            self._sleep(min(float(again), 10.0) if again.isdigit() else 2.0)
                            continue
                        if r.status_code == 401:
                            self.db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES "
                                            "('subsource_refused', 'true')")
                            raise LoginFailed("SubSource refused the key; enter it again in Settings")
                        if r.status_code == 429:
                            raise ProviderError("SubSource allows no more requests for now; try again later")
                        if r.status_code != 200:
                            raise ProviderError(f"SubSource answered HTTP {r.status_code}")
                        for chunk in r.iter_bytes():
                            data += chunk
                            if len(data) > MAX_SUBTITLE_BYTES:
                                raise UnusableFile("the download is too large")
                except httpx.HTTPError as e:
                    raise ProviderError(f"SubSource could not be reached ({type(e).__name__})") from None
                break
        if raw:
            return data
        try:
            found = json.loads(data)["data"]
        except (ValueError, KeyError, TypeError):
            raise ProviderError("SubSource sent an unexpected answer") from None
        return [x for x in found if isinstance(x, dict)] if isinstance(found, list) else []

    # ---- search ----------------------------------------------------------
    def _titles(self, q: Query) -> list[int]:
        """The site's numbers for this film, or for this season of the series."""
        tv = q.kind == "tv"
        ids = external_ids(q.path)
        name = q.series if tv else q.title
        kind = {"type": "series", "season": q.season} if tv else {"type": "movie"}

        def fits(m: dict) -> bool:
            if tv and m.get("season") not in (None, q.season):
                return False
            if "tmdb_id" in ids and str(m.get("tmdbId") or "") == str(ids["tmdb_id"]):
                return True
            if "imdb_id" in ids and m.get("imdbId"):
                return str(m["imdbId"]).removeprefix("tt").lstrip("0") == str(ids["imdb_id"])
            year = m.get("releaseYear")
            return _plain(name) in (_plain(m.get("title")), _plain(m.get("alternateTitle"))) \
                and (tv or not q.year or not year or abs(_number(year) - q.year) <= 1)
        searches = [{"searchType": "imdb", "imdb": f"tt{ids['imdb_id']:07d}", **kind}] if "imdb_id" in ids else []
        if _plain(name):
            searches.append({"searchType": "text", "q": _plain(name), **kind})
        for params in searches:
            answer = self._get("/movies/search", params)
            if found := [_number(m["movieId"]) for m in answer if _number(m.get("movieId")) and fits(m)]:
                return found[:2]
        return []

    def search(self, q: Query) -> Iterator[Candidate]:
        from ..subtitles import LANGUAGE_NAMES
        tv = q.kind == "tv"
        if tv and (q.season is None or q.episode is None):
            return
        wanted = _SPECIAL.get(q.language) or {_letters(LANGUAGE_NAMES.get(q.language))}
        ask = {} if q.language in _SPECIAL else {"language": next(iter(wanted))}
        episode = re.compile(rf"s0*{q.season}[ ._-]?e0*{q.episode}(?!\d)", re.I) if tv else None
        out = []
        for movie in self._titles(q):
            for s in self._get("/subtitles", {"movieId": movie, "limit": 100, "sort": "popular", **ask}):
                info = s.get("releaseInfo") or []
                names = [str(x) for x in (info if isinstance(info, list) else [info]) if x]
                several = _number(s.get("files")) > 1
                if not _number(s.get("subtitleId")) or _letters(s.get("language")) not in wanted:
                    continue
                if (s.get("hearingImpaired") and not q.hearing_impaired) or (s.get("foreignParts") and not q.forced):
                    continue
                if tv:  # this episode, or a pack with the whole season
                    names = [n for n in names if episode.search(n)] or (names if several else [])
                    if not names:
                        continue
                elif several:  # split over several discs, which does not fit one file
                    continue
                rating = s.get("rating") if isinstance(s.get("rating"), dict) else {}
                total = _number(rating.get("total"))
                out.append(Candidate(
                    int(s["subtitleId"]), max(names or [""], key=lambda n: release_score(q.path, n))[:200], False, True,
                    _number(s.get("downloads")), 10 * _number(rating.get("good")) / total if total else 0.0, self.id,
                    q.language, bool(s.get("hearingImpaired")), bool(s.get("foreignParts")),
                    {"episode": [q.season, q.episode]} if tv else {}))
        yield from sorted(out, key=lambda c: (not c.forced, release_score(q.path, c.release), c.rank), reverse=True)

    # ---- download --------------------------------------------------------
    def _file(self, c: Candidate) -> Path:
        ep = c.extra.get("episode")
        return self.cache_dir / (f"{int(c.file_id)}" + (f"-s{int(ep[0])}e{int(ep[1])}" if ep else "") + ".srt")

    def cached(self, c: Candidate) -> Path | None:
        return f if (f := self._file(c)).is_file() else None

    def download(self, c: Candidate) -> Path:
        if f := self.cached(c):
            return f
        data = self._get(f"/subtitles/{int(c.file_id)}/download", raw=True)
        extension, text = _unpack(data, c.extra.get("episode"))
        return save_srt(text, extension, c.language, self._file(c))


def _unpack(data: bytes, episode: list[int] | None) -> tuple[str, bytes]:
    """The one subtitle in the ZIP that fits. Only read in memory: its file names are never used as paths."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            files = [i for i in z.infolist() if i.filename.lower().endswith(TEXT_FILES)
                     and "__macosx" not in i.filename.lower()]
            if episode:
                named = re.compile(rf"(s0*{episode[0]}[ ._-]?e|(?<!\d)0*{episode[0]}x)0*{episode[1]}(?!\d)", re.I)
                files = [i for i in files if named.search(i.filename)] or (files if len(files) == 1 else [])
            if not files:
                raise UnusableFile("it has no text subtitle for this video")
            if len(files) > 1:
                raise UnusableFile("it has several subtitles, and it is not clear which one fits")
            with z.open(files[0]) as f:
                text = f.read(MAX_SUBTITLE_BYTES + 1)
    except ProviderError:
        raise
    except Exception:  # damaged, encrypted or packed in an unknown way
        raise UnusableFile("the downloaded file could not be opened") from None
    if len(text) > MAX_SUBTITLE_BYTES:
        raise UnusableFile("the subtitle is too large")
    return Path(files[0].filename).suffix.lower(), text
