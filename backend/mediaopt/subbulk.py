"""Find subtitles for many videos, one after the other.

Each video gets a row in ``subtitles`` whose ``request`` is a JSON object instead of a list of candidates: the search
happens when its turn comes. Each source keeps its own pauses between requests. A source that has no downloads left,
refuses the sign-in or fails several times in a row is not asked again. When none is left the rest is dropped, so
those videos can be tried another day.
"""

from __future__ import annotations

import json
from dataclasses import asdict

from . import secrets, subfetch
from .db import Database
from .providers.base import LoginFailed, NotConfigured, ProviderError, QuotaExhausted, best_first

KEY = "subtitle_bulk"
MARK = "request LIKE '{%'"
STRIKES = 3
_ACTIVE = "status IN ('queued','syncing','applying')"


def is_bulk(row: dict) -> bool:
    return (row["request"] or "").startswith("{")


def is_retry(row: dict) -> bool:
    return (row["request"] or "").startswith('[{"retry_source":')


class Bulk:
    def __init__(self, db: Database, pool):
        self.db, self.pool = db, pool

    # ---- state for the page ----------------------------------------------
    def _load(self) -> dict:
        return self.pool.setting(KEY, None) or {"total": 0, "done": 0, "saved": 0, "stopped": None, "skip": {},
                                                "strikes": {}}

    def _save(self, state: dict) -> None:
        self.db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?,?)", (KEY, json.dumps(state)))

    def running(self) -> bool:
        return bool(self.db.one(f"SELECT 1 FROM subtitles WHERE {MARK} AND {_ACTIVE}"))

    def progress(self) -> dict | None:
        """The current run or the last one; None if there was none."""
        s = self._load()
        if not s["total"]:
            return None
        return {"running": self.running(), "total": s["total"], "done": s["done"], "saved": s["saved"],
                "stopped": s["stopped"], "left_out": list(s["skip"].values())}

    # ---- starting and stopping -------------------------------------------
    def start(self, rows: list[tuple[int, str]], language: str, source: str | None, embed: bool) -> int:
        """``rows``: media id and the file name to save as."""
        if not [s for s in self.pool.subtitle_sources() if source in (None, s.id)]:
            raise LookupError("no subtitle source is set up and switched on (see Settings)")
        request = json.dumps({"source": source})
        with self.db.tx():
            if self.running():
                raise LookupError("subtitles are already being looked for; wait, or stop that first")
            for media_id, path in rows:
                self.db.execute("DELETE FROM subtitles WHERE media_id=? AND language=? AND request IS NOT NULL AND "
                                f"size_bytes IS NULL AND NOT {_ACTIVE}", (media_id, language))
                self.db.execute("INSERT INTO subtitles(media_id, kind, path, language, codec, is_text, origin, status, "
                                "request, embed) VALUES (?,'sidecar',?,?,'subrip',1,'online','queued',?,?)",
                                (media_id, path, language, request, int(embed)))
            self._save({"total": len(rows), "done": 0, "saved": 0, "stopped": None, "skip": {}, "strikes": {}})
        return len(rows)

    def stop(self, reason: str, always: bool = False) -> None:
        """Drop what is still waiting. The video being worked on is finished."""
        with self.db.tx():
            if self.db.execute(f"DELETE FROM subtitles WHERE {MARK} AND status='queued'").rowcount or always:
                self._save({**self._load(), "stopped": reason})

    # ---- one video -------------------------------------------------------
    def _sources(self, row: dict, state: dict) -> list:
        request = json.loads(row["request"])
        wanted = request[0]["retry_source"] if is_retry(row) else request["source"]
        return [s for s in self.pool.subtitle_sources() if wanted in (None, s.id) and s.id not in state["skip"]]

    def search(self, row: dict, media: dict, lib: dict, most: int) -> tuple[list[dict], list[str]]:
        """The best candidates for ``row``, and what went wrong."""
        retry = is_retry(row)
        state = {"skip": {}, "strikes": {}} if retry else self._load()
        problems, found = [], []
        query = subfetch.query_for(media, lib, row["language"], everything=True)
        query.forced = False
        sources = self._sources(row, state)
        if retry and not sources:
            return [], ["The chosen subtitle source is unavailable."]
        for s in sources:
            try:
                for n, c in enumerate(s.search(query), 1):
                    if not c.forced:
                        found.append(c)
                    if n >= 50:
                        break
                state["strikes"].pop(s.id, None)
            except (ProviderError, OSError, secrets.SecretStoreError) as e:
                problems.append(f"{s.name}: {e}")
                state["strikes"][s.id] = state["strikes"].get(s.id, 0) + 1
                if isinstance(e, QuotaExhausted | LoginFailed | NotConfigured) or state["strikes"][s.id] >= STRIKES:
                    state["skip"][s.id] = f"{s.name}: {e}"
        if not retry:
            with self.db.tx():
                self._save({**self._load(), "skip": state["skip"], "strikes": state["strikes"]})
        return [asdict(c) for c in best_first(found, query, bool(lib["allow_hearing_impaired"]))[:most]], problems

    def finished(self, row: dict, problems: dict[str, str]) -> None:
        """Count one video. ``problems``: sources that cannot be used any more, with the reason."""
        now = self.db.one("SELECT status FROM subtitles WHERE id=?", (row["id"],))
        if now and now["status"] in ("queued", "syncing", "applying"):  # the app is closing; it goes on next time
            return
        names = {s.id: s.name for s in self.pool.subtitle_sources()}
        with self.db.tx():
            state = self._load()
            state["skip"].update({k: f"{names.get(k, k)}: {v}" for k, v in problems.items()})
            saved = bool(now) and now["status"] in ("synced", "reported")
            state["saved"] += saved
            none_left = not self._sources(row, state)
            if none_left and not saved and now:  # not a fair try
                self.db.execute("DELETE FROM subtitles WHERE id=?", (row["id"],))
            else:
                state["done"] += 1
            self._save(state)
        if none_left:
            self.stop("; ".join(state["skip"].values()) or "no subtitle source is switched on", always=not saved)
