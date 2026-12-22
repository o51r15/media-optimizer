"""One anonymous GitHub release check per running installation every 24 hours."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time

import httpx

from .db import Database

LATEST = "https://api.github.com/repos/Amazing-Earth/media-optimizer/releases/latest"
DAY = 24 * 60 * 60
CACHE = "github_release_cache"
ENABLED = "daily_update_checks"
log = logging.getLogger(__name__)


def _metadata(response: httpx.Response) -> dict | None:
    if response.status_code == 404:
        return None  # no published release
    response.raise_for_status()
    data = response.json()
    tag = data.get("tag_name") if isinstance(data, dict) else None
    if not isinstance(tag, str) or not re.fullmatch(r"[vV]?[0-9]{1,5}(?:\.[0-9]{1,5}){2,3}", tag):
        raise ValueError("Unsupported version tag")
    assets = data.get("assets", [])
    if data.get("draft") or data.get("prerelease") or not isinstance(assets, list):
        raise ValueError("Expected a stable release")
    # Do not store remote URLs, descriptions or arbitrary assets.
    name = f"MediaOptimizer-{tag.lstrip('vV')}-setup.exe"
    installers = [{"name": name, "state": "uploaded", "size": a["size"]} for a in assets
                  if isinstance(a, dict) and a.get("name") == name and a.get("state") == "uploaded"
                  and type(a.get("size")) is int and a["size"] > 0]
    return {"tag_name": tag, "assets": installers[:1]}


async def _fetch() -> dict | None:
    async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client:
        return _metadata(await client.get(LATEST, headers={"Accept": "application/vnd.github+json"}))


class ReleaseChecks:
    def __init__(self, db: Database):
        self.db = db
        self._lock = asyncio.Lock()

    def status(self) -> dict:
        saved = {row["key"]: json.loads(row["value"]) for row in self.db.query(
            "SELECT key, value FROM settings WHERE key IN (?,?)", (CACHE, ENABLED))}
        return {**saved.get(CACHE, {}), "daily": saved.get(ENABLED, True)}

    async def check(self, *, manual: bool = False) -> dict:
        # Multiple pages can request the same check while one is already running.
        waiting = self._lock.locked()
        async with self._lock:
            previous = self.status()
            now = time.time()
            age = now - previous.get("attempted_at", 0)
            if waiting or (not manual and (not previous["daily"] or 0 <= age < DAY)):
                return previous
            cached = {k: previous[k] for k in ("checked_at", "release") if k in previous}
            cached["attempted_at"] = now
            try:
                cached["release"] = await asyncio.wait_for(_fetch(), timeout=12)
                cached["checked_at"] = time.time()
            except httpx.HTTPStatusError as e:
                cached["error"] = "limited" if e.response.status_code in (403, 429) else "unavailable"
            except (TimeoutError, httpx.TimeoutException):
                cached["error"] = "timeout"
            except httpx.HTTPError:
                cached["error"] = "offline"
            except ValueError:
                cached["error"] = "invalid"
            self.db.execute("INSERT INTO settings(key, value) VALUES (?, ?) "
                            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (CACHE, json.dumps(cached)))
            return self.status()

    async def run(self) -> None:
        while True:
            try:
                await self.check()
            except Exception:
                log.exception("Could not check for updates")
            # Recheck the local clock after wake or a preference change. No network call until due.
            await asyncio.sleep(60)
