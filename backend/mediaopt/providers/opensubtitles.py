"""OpenSubtitles.com REST API client (v1).

Written from the official documentation at https://opensubtitles.stoplight.io
(read 2026-12-15). Rules from it that shape this module:

* One API key per application. Apps that make each user create a key are banned, so the
  key is a developer setting (environment variable or command line), not a UI field.
* Downloads count against the signed-in user's own quota, which resets at midnight UTC.
  The request to ``/download`` is what counts, not fetching the file.
* At most 5 requests a second; login at most once a second, and never again with
  credentials that were refused.
* Search values are lowercase, sorted by name and without defaults; redirects are followed.
* A subtitle may be kept for the user who asked for it. Download links expire.
"""

from __future__ import annotations

import json
import os
import re
import struct
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx

from .. import __version__, secrets
from ..db import Database
from .base import (
    MAX_SUBTITLE_BYTES,
    Candidate,
    LoginFailed,
    NotConfigured,
    ProviderError,
    Query,
    QuotaExhausted,
    save_srt,
)

SERVICE = "OpenSubtitles"
KEY_ENV = "MEDIAOPT_OPENSUBTITLES_API_KEY"
DEFAULT_HOST = "api.opensubtitles.com"
API_HOSTS = (DEFAULT_HOST, "vip-api.opensubtitles.com")
MIN_INTERVAL_S = 0.25  # the limit is 5 requests a second
LOGIN_INTERVAL_S = 1.0
TOKEN_LIFETIME_S = 23 * 3600  # valid for 24 hours
HASH_SIZES = (131072, 9_000_000_000)  # the site only indexes files between these sizes
DEFAULT_MAX_CANDIDATES = 3

# ISO 639-2 -> codes used by the site, where they are not simply the two-letter code.
_SPECIAL_CODES = {"por": ["pt-br", "pt-pt"], "zho": ["zh-cn", "zh-tw"], "nob": ["no"], "nor": ["no"]}


def movie_hash(path: str) -> str | None:
    """Size plus the 64-bit little-endian sums of the first and last 64 KiB."""
    size = os.path.getsize(path)
    if not HASH_SIZES[0] < size < HASH_SIZES[1]:
        return None
    total = size
    with open(path, "rb") as f:
        for start in (0, size - 65536):
            f.seek(start)
            total += sum(struct.unpack("<8192Q", f.read(65536)))
    return f"{total & 0xFFFFFFFFFFFFFFFF:016x}"


def external_ids(path: str) -> dict[str, int]:
    """IDs that Radarr, Sonarr or Plex naming puts in folder and file names."""
    out = {}
    if m := re.search(r"\btt0*(\d{4,})\b", path):
        out["imdb_id"] = int(m.group(1))
    if m := re.search(r"[{\[]tmdb(?:id)?[-=](\d+)[}\]]", path, re.I):
        out["tmdb_id"] = int(m.group(1))
    return out


def _site_codes(language: str) -> list[str]:
    from ..subtitles import LANG2
    return _SPECIAL_CODES.get(language) or ([LANG2[language]] if language in LANG2 else [])


def _plain(text: str | None) -> str:
    return re.sub(r"[\W_]+", " ", (text or "").lower()).strip()


def _next_reset(now: float) -> float:
    d = datetime.fromtimestamp(now, UTC) + timedelta(days=1)
    return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


class OpenSubtitles:
    id, name, automatic, warning = "opensubtitles", SERVICE, True, ""

    def __init__(self, db: Database, cache_dir: Path, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time):
        self.db, self.cache_dir = db, Path(cache_dir)
        self._sleep, self._clock = sleep, clock
        self._http = httpx.Client(timeout=30, transport=transport, follow_redirects=False, trust_env=False)
        self._lock = threading.RLock()
        self._last = 0.0
        self._token: str | None = None
        self._token_until = 0.0
        self._host = DEFAULT_HOST

    # ---- configuration ---------------------------------------------------
    def _key(self) -> str | None:
        return os.environ.get(KEY_ENV) or secrets.get_secret(SERVICE, "api-key") or secrets.built_in("opensubtitles")

    def _setting(self, key: str, default=None):
        r = self.db.one("SELECT value FROM settings WHERE key=?", (f"opensubtitles_{key}",))
        return json.loads(r["value"]) if r else default

    def _store(self, key: str, value) -> None:
        self.db.execute("INSERT INTO settings(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE "
                        "SET value=excluded.value", (f"opensubtitles_{key}", json.dumps(value)))

    @property
    def max_candidates(self) -> int:
        return int(self._setting("max_candidates", DEFAULT_MAX_CANDIDATES))

    def status(self) -> dict:
        """For the UI. Never contains the password or the key."""
        try:
            key, user, password = (bool(self._key()), secrets.get_secret(SERVICE, "username"),
                                   bool(secrets.get_secret(SERVICE, "password")))
            store_error = None
        except secrets.SecretStoreError as e:
            key, user, password, store_error = False, None, False, str(e)
        refused = bool(self._setting("login_refused", False))
        quota = self._setting("quota")
        if quota and quota["reset_at"] <= self._clock():
            quota = {**quota, "remaining": None}  # a new day: unknown until the next request
        return {"app_key_set": key, "username": user, "password_set": password, "login_refused": refused,
                "ready": bool(key and user and password and not refused), "quota": quota,
                "max_candidates": self.max_candidates, "error": store_error}

    @property
    def ready(self) -> bool:
        return self.status()["ready"]

    def set_account(self, username: str, password: str) -> None:
        with self._lock:
            secrets.set_secret(SERVICE, "username", username)
            secrets.set_secret(SERVICE, "password", password)
            self._forget_session()

    def remove_account(self) -> None:
        with self._lock:
            self.close()
            for name in ("username", "password"):
                secrets.delete_secret(SERVICE, name)
            self._forget_session()

    def _forget_session(self) -> None:
        self._token, self._host = None, DEFAULT_HOST
        self.db.execute("DELETE FROM settings WHERE key IN ('opensubtitles_quota','opensubtitles_login_refused')")

    def check_account(self) -> dict:
        """Sign in and refresh the quota (one login, no downloads)."""
        with self._lock:
            self._token = None
            self._login()
            return self.status()

    def close(self) -> None:
        """End the session, as the site asks."""
        with self._lock:
            if self._token:
                try:
                    self._request("DELETE", "/logout")
                except (ProviderError, httpx.HTTPError, secrets.SecretStoreError):
                    pass
                self._token = None

    # ---- requests --------------------------------------------------------
    def _send(self, method: str, url: str, headers: dict, body: dict | None, interval: float) -> httpx.Response:
        wait = self._last + interval - self._clock()
        if wait > 0:
            self._sleep(min(wait, interval))
        self._last = self._clock()
        try:
            with self._http.stream(method, url, headers=headers, json=body) as response:
                data = bytearray()
                for chunk in response.iter_bytes():
                    if len(data) + len(chunk) > MAX_SUBTITLE_BYTES:
                        raise ProviderError("OpenSubtitles response exceeds the size limit")
                    data.extend(chunk)
                # iter_bytes has already handled any transfer encoding.
                meta = {k: v for k, v in response.headers.items() if k not in ("content-encoding", "content-length")}
                return httpx.Response(response.status_code, headers=meta, content=bytes(data), request=response.request)
        except httpx.HTTPError as e:
            raise ProviderError(f"OpenSubtitles could not be reached ({type(e).__name__})") from None

    def _request(self, method: str, path: str, params: dict | None = None, body: dict | None = None,
                 interval: float = MIN_INTERVAL_S) -> httpx.Response:
        with self._lock:
            key = self._key()
            if not key:
                raise NotConfigured("the app's OpenSubtitles key is not set")
            headers = {"Accept": "*/*", "Api-Key": key, "User-Agent": f"MediaOptimizer v{__version__}"}
            if self._token:
                headers["Authorization"] = f"Bearer {self._token}"
            url = str(httpx.URL(f"https://{self._host}/api/v1{path}", params=sorted((params or {}).items())))
            retried = False
            for _ in range(6):
                r = self._send(method, url, headers, body, interval)
                if r.is_redirect and method == "GET":
                    url = urljoin(url, r.headers.get("location", ""))
                    target = urlparse(url)
                    if target.scheme != "https" or target.hostname not in API_HOSTS:
                        raise ProviderError("OpenSubtitles redirected to an unexpected address")  # keep the key safe
                    continue
                # Only searches and account lookups are repeated: a repeated download could count twice.
                if method == "GET" and not retried and (r.status_code == 429 or r.status_code >= 500) \
                        and not _bad_token(r):
                    retried = True
                    pause = _number(r.headers.get("ratelimit-reset"), 1.0) if r.status_code == 429 else 1.0
                    self._sleep(min(pause, 10.0))
                    continue
                return r
            raise ProviderError("OpenSubtitles redirected too many times")

    def _login(self) -> None:
        user, password = secrets.get_secret(SERVICE, "username"), secrets.get_secret(SERVICE, "password")
        if not user or not password:
            raise NotConfigured("no OpenSubtitles account is set up")
        if self._setting("login_refused", False):
            raise LoginFailed("OpenSubtitles refused this username and password; enter them again in Settings")
        self._token, self._host = None, DEFAULT_HOST
        r = self._request("POST", "/login", body={"username": user, "password": password}, interval=LOGIN_INTERVAL_S)
        if r.status_code == 401:
            self._store("login_refused", True)
            raise LoginFailed("OpenSubtitles refused this username and password")
        data = _json(r)
        if r.status_code != 200 or not data.get("token"):
            raise ProviderError(_problem(r))
        host = str(data.get("base_url") or DEFAULT_HOST).removeprefix("https://").strip("/")
        self._host = host if host in API_HOSTS else DEFAULT_HOST
        self._token, self._token_until = data["token"], self._clock() + TOKEN_LIFETIME_S
        info = self._request("GET", "/infos/user")
        if info.status_code != 200:
            raise ProviderError(_problem(info))
        user_info = _json(info).get("data") or {}
        self._save_quota(user_info.get("remaining_downloads"), user_info.get("allowed_downloads"))

    def _signed_in(self, method: str, path: str, **kw) -> httpx.Response:
        if not self._token or self._clock() >= self._token_until:
            self._login()
        r = self._request(method, path, **kw)
        if _bad_token(r):  # refused before it was counted
            self._login()
            r = self._request(method, path, **kw)
        return r

    def _save_quota(self, remaining, allowed=None, reset_utc: str | None = None) -> None:
        if not isinstance(remaining, (int, float)):
            return
        now = self._clock()
        reset = _next_reset(now)
        if reset_utc:
            try:
                reset = datetime.fromisoformat(reset_utc.replace("Z", "+00:00")).timestamp()
            except ValueError:
                pass
        old = self._setting("quota") or {}
        self._store("quota", {"remaining": max(0, int(remaining)), "allowed": allowed or old.get("allowed"),
                              "reset_at": reset})

    # ---- search ----------------------------------------------------------
    def search(self, q: Query) -> Iterator[Candidate]:
        """Best candidates first: exact file, then known IDs, then title. Later searches run only if needed."""
        codes = _site_codes(q.language)
        if not codes:
            raise ProviderError(f"OpenSubtitles has no code for language {q.language!r}")
        common = {"languages": ",".join(sorted(codes)), "ai_translated": "exclude"}
        if not q.forced:
            common["foreign_parts_only"] = "exclude"
        if not q.hearing_impaired:
            common["hearing_impaired"] = "exclude"
        episode = q.kind == "tv"
        numbers = {"season_number": q.season, "episode_number": q.episode} if episode else {}
        if episode and None in numbers.values():
            numbers = None  # without both numbers only an exact file match is safe

        searches: list[tuple[dict, bool]] = []
        if digest := movie_hash(q.path):
            searches.append(({"moviehash": digest, "moviehash_match": "only"}, True))
        if numbers is not None:
            for name, value in external_ids(q.path).items():
                searches.append(({f"parent_{name}" if episode else name: value, **numbers}, False))
            if text := _plain(q.series if episode else q.title):
                extra = {"type": "episode", **numbers} if episode else {"type": "movie"}
                if q.year and not episode:
                    extra["year"] = q.year
                searches.append(({"query": text, **extra}, False))
        seen: set[int] = set()
        for params, by_hash in searches:
            with self._lock:
                search = self._signed_in if self._token else self._request
                r = search("GET", "/subtitles", params={**common, **params})
            if r.status_code != 200:
                raise ProviderError(_problem(r))
            found = [c for c in (self._candidate(item, q, by_hash) for item in _json(r).get("data") or []) if c]
            for c in sorted(found, key=lambda c: c.rank, reverse=True):
                if c.file_id not in seen:
                    seen.add(c.file_id)
                    yield c

    @staticmethod
    def _candidate(item: dict, q: Query, by_hash: bool) -> Candidate | None:
        a = item.get("attributes") or {}
        files = a.get("files") or []
        if len(files) != 1 or not files[0].get("file_id"):  # subtitles split over several discs do not fit one file
            return None
        if str(a.get("language")).lower() not in _site_codes(q.language):
            return None
        if a.get("ai_translated") or a.get("machine_translated") \
                or (a.get("foreign_parts_only") and not q.forced) \
                or (a.get("hearing_impaired") and not q.hearing_impaired):
            return None
        if by_hash and not a.get("moviehash_match"):
            return None
        f = a.get("feature_details") or {}
        if not by_hash:
            if q.kind == "tv" and (f.get("season_number"), f.get("episode_number")) != (q.season, q.episode):
                return None
            if q.kind != "tv" and q.year and f.get("year") and abs(f["year"] - q.year) > 1:
                return None
        wanted, title = (q.series, f.get("parent_title")) if q.kind == "tv" else (q.title, f.get("title"))
        return Candidate(int(files[0]["file_id"]), str(a.get("release") or files[0].get("file_name") or "")[:200],
                         bool(a.get("moviehash_match")), bool(wanted) and _plain(wanted) == _plain(title),
                         int(a.get("download_count") or 0), float(a.get("ratings") or 0), OpenSubtitles.id, q.language,
                         bool(a.get("hearing_impaired")), bool(a.get("foreign_parts_only")))

    # ---- download --------------------------------------------------------
    def cached(self, c: Candidate) -> Path | None:
        f = self.cache_dir / f"{int(c.file_id)}.srt"
        try:
            if not f.is_file() or f.stat().st_size > MAX_SUBTITLE_BYTES:
                return None
            data = f.read_bytes()
            if b"-->" not in data or b"<html" in data.lower():
                return None
            try:
                data.decode("utf-8-sig")
            except UnicodeDecodeError:
                return save_srt(data, ".srt", c.language, f)
            return f
        except (OSError, ProviderError):
            return None

    def download(self, c: Candidate) -> Path:
        """Return the subtitle file, using one download of the daily quota unless it is cached."""
        with self._lock:
            if f := self.cached(c):
                return f
            if not self._token or self._clock() >= self._token_until:
                self._login()
            quota = self._setting("quota")
            if not quota or quota["reset_at"] <= self._clock():
                info = self._signed_in("GET", "/infos/user")
                user_info = _json(info).get("data") or {}
                if info.status_code != 200 or not isinstance(user_info.get("remaining_downloads"), (int, float)):
                    raise ProviderError("could not check the OpenSubtitles download quota")
                self._save_quota(user_info["remaining_downloads"], user_info.get("allowed_downloads"))
                quota = self._setting("quota")
            if quota["remaining"] <= 0:
                raise QuotaExhausted(_quota_text(quota))
            r = self._signed_in("POST", "/download", body={"file_id": c.file_id, "sub_format": "srt"})
            data = _json(r)
            self._save_quota(data.get("remaining"), reset_utc=data.get("reset_time_utc"))
            if r.status_code == 406 and isinstance(data.get("remaining"), (int, float)) and data["remaining"] <= 0:
                raise QuotaExhausted(_quota_text(self._setting("quota")))
            if r.status_code != 200 or not data.get("link"):
                raise ProviderError(_problem(r))
            try:
                return self._fetch(data["link"], c)
            except ProviderError:  # this download is already counted, so try its link once more
                self._sleep(1)
                return self._fetch(data["link"], c)

    def _fetch(self, link: str, c: Candidate) -> Path:
        # The link needs no key or login, so none is sent.
        for _ in range(5):
            u = urlparse(link)
            if u.scheme != "https" or not f".{u.hostname or ''}".endswith(".opensubtitles.com"):
                raise ProviderError("OpenSubtitles returned an unexpected download address")
            try:
                with self._http.stream("GET", link, headers={"User-Agent": f"MediaOptimizer v{__version__}"}) as r:
                    if r.is_redirect:
                        link = urljoin(link, r.headers.get("location", ""))
                        continue
                    if r.status_code != 200:
                        raise ProviderError(f"subtitle download failed (HTTP {r.status_code})")
                    data = b""
                    for chunk in r.iter_bytes():
                        data += chunk
                        if len(data) > MAX_SUBTITLE_BYTES:
                            raise ProviderError("the downloaded subtitle is too large")
            except httpx.HTTPError as e:
                raise ProviderError(f"subtitle download failed ({type(e).__name__})") from None
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            target = self.cache_dir / f"{int(c.file_id)}.srt"
            return save_srt(bytes(data), ".srt", c.language, target)
        raise ProviderError("subtitle download was redirected too many times")


def _json(r: httpx.Response) -> dict:
    try:
        data = r.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _bad_token(r: httpx.Response) -> bool:
    return r.status_code in (401, 406, 500) and "invalid token" in str(_json(r).get("message", "")).lower()


def _number(text: str | None, default: float) -> float:
    try:
        return max(float(text), 0.0)
    except (TypeError, ValueError):
        return default


def _problem(r: httpx.Response) -> str:
    return f"OpenSubtitles answered HTTP {r.status_code}: {str(_json(r).get('message') or 'no details')[:200]}"


def _quota_text(quota: dict) -> str:
    at = datetime.fromtimestamp(quota["reset_at"], UTC)
    return f"today's OpenSubtitles downloads are used up; more from {at:%Y-%m-%d %H:%M} UTC"
