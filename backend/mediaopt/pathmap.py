"""Translate folders between this computer and another server.

Radarr, Sonarr, Plex and Jellyfin often run on another machine or in a container, so
``/movies/Film/film.mkv`` there can be ``M:\\Media\\Movies\\Film\\film.mkv`` here. A mapping is
``{"remote": "/movies", "local": "M:\\Media\\Movies"}``. Everything here only compares text;
nothing touches the disk or the network.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import re

# Network drives of this computer, {"M": r"\\server\share"}. A folder can be reached both ways, so
# \\server\share\Media and M:\Media count as the same folder. Set once when the app starts.
_shares: dict[str, str] = {}


def same_drives(drives: dict[str, str]) -> None:
    _shares.clear()
    # Expand the letter to its full UNC path. This also handles a drive mapped
    # below a share root, and several letters pointing at overlapping folders.
    _shares.update({f"{letter.upper()}:": share.rstrip("\\/") for letter, share in drives.items()})


def is_windows_path(path: str) -> bool:
    return bool(re.match(r"[A-Za-z]:[\\/]", path)) or path.startswith("\\\\")


def is_absolute(path: str) -> bool:
    return is_windows_path(path) or path.startswith("/")


def _parts(path: str) -> list[str]:
    """Path as comparable pieces; the first one tells drives, shares and / apart."""
    if is_windows_path(path):
        drive, rest = ntpath.splitdrive(path)
        drive = drive.replace("/", "\\")
        if drive.upper() in _shares:
            drive, prefix = ntpath.splitdrive(_shares[drive.upper()])
            rest = prefix + rest
        return [drive, *[p for p in re.split(r"[\\/]", rest) if p]]
    return ["/", *[p for p in path.split("/") if p]]


def _below(path: str, root: str) -> list[str] | None:
    """The pieces of ``path`` under ``root``, or None if it is not inside."""
    p, r = _parts(path), _parts(root)
    fold = str.lower if is_windows_path(root) else str
    if [fold(x) for x in p[:len(r)]] != [fold(x) for x in r] or ".." in p:
        return None
    return p[len(r):]


def under_root(path: str, root: str) -> str | None:
    """Use the library's drive spelling even when an import used a share alias."""
    parts = _below(path, root)
    if parts is None or is_windows_path(root) != is_windows_path(path):
        return None
    return (ntpath if is_windows_path(root) else posixpath).join(root, *parts)


def contains(root: str, path: str) -> bool:
    return is_windows_path(root) == is_windows_path(path) and _below(path, root) is not None


def _translate(path: str, mappings: list[dict], src: str, dst: str) -> str | None:
    best = None
    for m in mappings:
        if contains(m[src], path) and (best is None or len(_parts(m[src])) > len(_parts(best[src]))):
            best = m
    if not best:
        return None
    join = ntpath.join if is_windows_path(best[dst]) else posixpath.join
    return join(best[dst], *_below(path, best[src]))


def to_local(path: str, mappings: list[dict]) -> str | None:
    """The path on this computer, or None if it cannot exist here."""
    found = _translate(path, mappings, "remote", "local")
    if found:
        return found
    same_system = is_windows_path(path) if os.name == "nt" else path.startswith("/")
    return path if same_system and ".." not in _parts(path) else None


def all_remote(path: str, mappings: list[dict]) -> list[str]:
    """Every way the other server may name this path, most likely first. More than one only if two of its folders
    were matched to the same folder here."""
    out = [to_remote(path, mappings)]
    for m in mappings:
        if (p := _translate(path, [m], "local", "remote")) and p not in out:
            out.append(p)
    return out


def to_remote(path: str, mappings: list[dict]) -> str:
    """The path as the other server sees it (unchanged when nothing is mapped)."""
    return _translate(path, mappings, "local", "remote") or path


def match_root(remote_file: str, remote_root: str, local_file: str) -> str | None:
    """Where ``remote_root`` is here, if both paths are the same file: what is left of ``local_file`` without the part
    below the root. None if the part below differs."""
    below = _below(remote_file, remote_root)
    for name in reversed(below or []):
        head, tail = os.path.split(local_file)
        if tail.casefold() != name.casefold():
            return None
        local_file = head
    return local_file if below else None


def sibling(remote: str, known_remote: str, known_local: str) -> str | None:
    """Where ``remote`` should be, next to a folder whose place is known: H:\\Media\\Movies at M:\\Media\\Movies says
    that H:\\Media\\Shows is M:\\Media\\Shows."""
    while last_name(known_remote) and last_name(known_remote).casefold() == last_name(known_local).casefold():
        split = ntpath if is_windows_path(known_remote) else posixpath
        known_remote, known_local = split.dirname(known_remote), os.path.dirname(known_local)
        if contains(known_remote, remote):
            return os.path.join(known_local, *_below(remote, known_remote))
    return None


def last_name(path: str) -> str:
    """The folder's own name; empty for a drive or /."""
    if is_windows_path(path) and not ntpath.splitdrive(path)[1].strip("\\/"):
        return ""
    parts = _parts(path)
    return parts[-1] if len(parts) > 1 else ""
