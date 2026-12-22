"""Shared rules for calling a server the user runs (Radarr, Sonarr, Plex, Jellyfin).

Redirects are not followed, so a key only ever goes to the address the user entered, and
error messages never contain the key.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

import httpx

from .base import MAX_SUBTITLE_BYTES


class ServiceError(RuntimeError):
    pass


def clean_url(url: str) -> str:
    u = url.strip().rstrip("/")
    try:
        p = urlsplit(u)
        p.port  # noqa: B018 - raises ValueError when it is not a number
    except ValueError:
        raise ServiceError("the address is not valid") from None
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ServiceError("enter the full address, for example http://192.168.1.10:7878")
    if p.username or p.password or p.query or p.fragment:
        raise ServiceError("enter only the address, without a user name, key or anything after a ? or #")
    return u


def call(name: str, url: str, method: str, path: str, headers: dict[str, str],
         transport: httpx.BaseTransport | None = None, timeout: float = 30, raw: bool = False, **kw):
    """Make one request and return the decoded JSON (None for an empty answer), or the bytes if ``raw``."""
    try:
        with httpx.Client(timeout=timeout, transport=transport, follow_redirects=False, trust_env=False) as c:
            with c.stream(method, url + path, headers={"Accept": "application/json", **headers}, **kw) as r:
                limit = MAX_SUBTITLE_BYTES if raw else 32 * 1024 * 1024
                payload = bytearray()
                for chunk in r.iter_bytes():
                    if len(payload) + len(chunk) > limit:
                        raise ServiceError(f"{name} returned more than {limit} bytes")
                    payload.extend(chunk)
    except httpx.TimeoutException:
        raise ServiceError(f"{name} did not answer in time") from None
    except httpx.HTTPError as e:
        raise ServiceError(f"could not reach {name} at {url} ({type(e).__name__})") from None
    if r.status_code in (401, 403):
        raise ServiceError(f"{name} refused the key")
    if r.is_redirect:
        raise ServiceError(f"{name} sent a redirect; check the address, including http or https "
                           "and any path after the port")
    if r.status_code >= 400:
        raise ServiceError(f"{name} answered with error {r.status_code}")
    if raw:
        return bytes(payload)
    if not payload:
        return None
    try:
        return json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ServiceError(f"the answer from {url} does not look like {name}") from None
