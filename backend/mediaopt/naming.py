"""Best-effort title / season / episode extraction from Radarr/Sonarr-style paths.

Radarr/Sonarr metadata (when connected) overrides these guesses; this keeps
the app useful with no integrations configured.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePath

_SXXEYY = re.compile(r"[Ss](\d{1,4})[ ._-]?[Ee](\d{1,3})")
_NXNN = re.compile(r"\b(\d{1,4})x(\d{2,3})\b")
_YEAR = re.compile(r"[\(\[ ._-]((?:19|20)\d{2})[\)\] ._-]")
_SEASON_DIR = re.compile(r"^(?:season|series|s)[ ._-]?(\d{1,4})$", re.I)
_JUNK = re.compile(r"[._]+")


@dataclass
class ParsedName:
    title: str
    year: int | None = None
    series: str | None = None
    season: int | None = None
    episode: int | None = None


def _clean(s: str) -> str:
    s = _JUNK.sub(" ", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip(" -[]()")


def parse(rel_path: str, kind: str) -> ParsedName:
    p = PurePath(rel_path.replace("\\", "/"))
    stem = p.stem
    parts = list(p.parts[:-1])

    if kind == "tv":
        m = _SXXEYY.search(stem) or _NXNN.search(stem)
        season = int(m.group(1)) if m else None
        episode = int(m.group(2)) if m else None
        series = None
        # Prefer "Series/Season 01/file" folder layout.
        if parts:
            index = next((i for i in range(len(parts) - 1, -1, -1)
                          if _SEASON_DIR.match(parts[i].strip())), len(parts))
            top = parts[max(0, index - 1)]
            series = _clean(_YEAR.sub(" ", f" {top} ")) or _clean(top)
            if season is None and index < len(parts):
                sm = _SEASON_DIR.match(parts[index].strip())
                if sm:
                    season = int(sm.group(1))
        if not series:
            series = _clean(stem[: m.start()]) if m else _clean(stem)
        title = _clean(stem[m.end():]) if m else _clean(stem)
        return ParsedName(title=title or stem, series=series, season=season, episode=episode)

    # Movies: "Title (Year)/Title (Year) [quality].mkv"
    fallback = None
    for source in (parts[-1:] + [stem]):
        source = re.split(r"(?i)(?:^|[ ._\[\(-])(?:\d{3,5}x\d{3,5}|\d{3,4}[pi])(?=$|[ ._\]\)-])", source)[0] or source
        fallback = fallback or _clean(source)
        candidates = [m for m in re.finditer(r"(?<![^\W_])(?:19|20)\d{2}(?![^\W_])", source)
                      if _clean(source[:m.start()])]
        if candidates:
            ym = next((m for m in candidates if source[m.start()-1] in "(["), candidates[-1])
            return ParsedName(title=_clean(source[:ym.start()]), year=int(ym.group()))
    return ParsedName(title=fallback or stem)
