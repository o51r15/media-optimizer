"""Plex and Jellyfin: refresh the folder of a replaced file, and see whether anyone is watching.

Written from Plex's API reference (developer.plex.tv/pms, 1.2.5) and Jellyfin's API
description (api.jellyfin.org, 12.4), read 2026-12-15.
"""

from __future__ import annotations

from collections.abc import Iterator

import httpx

from .. import __version__, pathmap
from ..config import APP_NAME
from .http import ServiceError, call

NAMES = {"plex": "Plex", "jellyfin": "Jellyfin"}
PLAYING_TIMEOUT = 10.0
PAGE = 500


class MediaServer:
    app = ""

    def __init__(self, url: str, key: str, transport: httpx.BaseTransport | None = None):
        self.name, self.url, self._key, self._transport = NAMES[self.app], url, key, transport

    def _headers(self) -> dict[str, str]:
        raise NotImplementedError

    def files(self, folder: str) -> Iterator[tuple[str, int]]:
        return iter(())  # only Plex is asked for its files

    def _call(self, method: str, path: str, **kw):
        return call(self.name, self.url, method, path, self._headers(), self._transport, **kw)

    def _dict(self, value) -> dict:
        if not isinstance(value, dict):
            raise ServiceError(f"unexpected answer from {self.name}")
        return value


class Plex(MediaServer):
    app = "plex"

    def _headers(self):
        return {"X-Plex-Token": self._key, "X-Plex-Client-Identifier": APP_NAME, "X-Plex-Product": APP_NAME,
                "X-Plex-Version": __version__}

    def _container(self, path: str, **kw) -> dict:
        return self._dict(self._dict(self._call("GET", path, **kw)).get("MediaContainer"))

    def _sections(self) -> list[tuple[str, list[str], bool]]:
        """Key, folders, and whether it holds shows."""
        return [(str(d["key"]), [x["path"] for x in d.get("Location") or [] if x.get("path")], d["type"] == "show")
                for d in self._container("/library/sections/all").get("Directory") or []
                if d.get("type") in ("movie", "show")]

    def version(self) -> str:
        self._sections()  # /identity answers without a token, so prove that the token works
        return str(self._container("/identity").get("version") or "")

    def root_folders(self) -> list[str]:
        return [p for _, folders, _ in self._sections() for p in folders]

    def refresh(self, folder: str) -> bool:
        """Look again at one folder. False if no Plex library covers it."""
        found = [key for key, roots, _ in self._sections() if any(pathmap.contains(r, folder) for r in roots)]
        for key in found:
            self._call("GET", f"/library/sections/{key}/refresh", params={"path": folder})
        return bool(found)

    def _parts(self, section: str, episodes: bool, **extra) -> Iterator[tuple[dict, dict]]:
        """Every film or episode of a section, with each of its files."""
        start = 0
        while True:
            items = self._container(f"/library/sections/{section}/all", timeout=60, params={
                "type": 4 if episodes else 1, **extra,
                "X-Plex-Container-Start": start, "X-Plex-Container-Size": PAGE}).get("Metadata") or []
            for m in items:
                for part in (p for media in m.get("Media") or [] for p in media.get("Part") or []):
                    yield m, part
            start += PAGE
            if len(items) != PAGE:
                return

    def files(self, folder: str) -> Iterator[tuple[str, int]]:
        """Path and size of the files in one library folder."""
        for key, roots, shows in self._sections():
            if folder in roots:
                for _, part in self._parts(key, shows):
                    if part.get("file") and pathmap.contains(folder, part["file"]):
                        yield part["file"], int(part.get("size") or 0)

    # ---- subtitles (see plexsubs.py) ----
    def find_file(self, file: str, episode: bool, title: str | None) -> dict | None:
        """The film or episode that has this file: {"item", "part"}."""
        def plain(path) -> str:
            return str(path or "").replace("\\", "/").casefold()
        for key, roots, _ in self._sections():
            if not any(pathmap.contains(r, file) for r in roots):
                continue
            for extra in ([{"title": title}] if title else []) + [{}]:  # by title first: a whole library is slow
                for m, part in self._parts(key, episode, **extra):
                    if plain(part.get("file")) == plain(file):
                        return {"item": int(m["ratingKey"]), "part": int(part["id"])}
        return None

    def search_subtitles(self, item: dict, language: str) -> list[dict]:
        found = self._container(f"/library/metadata/{item['item']}/subtitles", timeout=60,
                                params={"language": language, "hearingImpaired": 0, "forced": 0})
        return [s for s in found.get("Stream") or [] if isinstance(s, dict)]

    def subtitle_streams(self, item: dict) -> list[dict]:
        """The subtitles Plex knows for this file, in it or beside it."""
        found = self._container(f"/library/metadata/{item['item']}").get("Metadata") or []
        return [s for m in found for media in m.get("Media") or [] for p in media.get("Part") or []
                if int(p.get("id") or 0) == item["part"]
                for s in p.get("Stream") or [] if s.get("streamType") == 3 and s.get("id")]

    def add_subtitle(self, item: dict, key: str) -> None:
        self._call("PUT", f"/library/metadata/{item['item']}/subtitles", params={"key": key}, raw=True)

    def read_subtitle(self, stream: int) -> bytes:
        return self._call("GET", f"/library/streams/{stream}.srt", params={"format": "srt", "encoding": "utf-8"},
                          raw=True)

    def select_subtitle(self, item: dict, stream: int) -> None:
        """Switch this subtitle on; 0 switches subtitles off."""
        self._call("PUT", f"/library/parts/{item['part']}", params={"subtitleStreamID": stream, "allParts": 1},
                   raw=True)

    def remove_subtitle(self, stream: int) -> None:
        self._call("DELETE", f"/library/streams/{stream}", raw=True)

    def playing(self) -> int:
        """How many videos are being watched now. Paused videos and music do not count."""
        items = self._container("/status/sessions", timeout=PLAYING_TIMEOUT).get("Metadata") or []
        return sum((x.get("Player") or {}).get("state") in ("playing", "buffering") and x.get("type") != "track"
                   for x in items)


class Jellyfin(MediaServer):
    app = "jellyfin"

    def _headers(self):
        return {"Authorization": f'MediaBrowser Token="{self._key}"'}

    def version(self) -> str:
        info = self._dict(self._call("GET", "/System/Info"))
        if not info.get("Version"):
            raise ServiceError("this address does not belong to Jellyfin")
        return str(info["Version"])

    def root_folders(self) -> list[str]:
        folders = self._call("GET", "/Library/VirtualFolders")
        if not isinstance(folders, list):
            raise ServiceError(f"unexpected answer from {self.name}")
        return [p for f in folders if f.get("CollectionType") in ("movies", "tvshows", "mixed", None)
                for p in f.get("Locations") or []]

    def refresh(self, folder: str) -> bool:
        if not any(pathmap.contains(r, folder) for r in self.root_folders()):
            return False
        self._call("POST", "/Library/Media/Updated", json={"Updates": [{"Path": folder, "UpdateType": "Modified"}]})
        return True

    def playing(self) -> int:
        sessions = self._call("GET", "/Sessions", timeout=PLAYING_TIMEOUT)
        if not isinstance(sessions, list):
            raise ServiceError(f"unexpected answer from {self.name}")
        return sum(bool(s.get("NowPlayingItem")) and not (s.get("PlayState") or {}).get("IsPaused")
                   and s["NowPlayingItem"].get("MediaType") != "Audio" for s in sessions)


SERVERS = {"plex": Plex, "jellyfin": Jellyfin}
