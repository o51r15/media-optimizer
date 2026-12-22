"""Find a missing subtitle online: download candidates one at a time and keep the first that fits the audio."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from . import secrets
from .engines import subsync
from .providers.base import Candidate, LoginFailed, NotConfigured, ProviderError, Query, QuotaExhausted


class NoMatch(RuntimeError):
    pass


@dataclass
class Budget:
    """Downloads still allowed for one video."""
    left: int


@dataclass
class Pick:
    file: Path  # UTF-8 SRT with corrected timing
    release: str
    message: str
    result: subsync.SyncResult = field(repr=False)
    source: object = None
    candidate: Candidate | None = None
    verdict: str = "shift"  # shift | in_sync | unchecked
    warnings: list[str] = field(default_factory=list)


def wanted_languages(lib: dict) -> list[str]:
    return json.loads(lib["subtitle_languages"] or "[]") if lib["download_subtitles"] else []


def missing_languages(lib: dict, present: list[tuple[str | None, bool]]) -> list[str]:
    """Wanted languages with no full text subtitle. ``present``: (language, forced) of each text subtitle.

    A subtitle without a language tag may be any language, so it counts as a match and nothing is downloaded.
    """
    have = {lang for lang, forced in present if not forced}
    return [] if None in have else [w for w in wanted_languages(lib) if w not in have]


def name_of(language: str) -> str:
    from .subtitles import LANGUAGE_NAMES
    return LANGUAGE_NAMES.get(language, language)


def query_for(media: dict, lib: dict, language: str, everything: bool = False) -> Query:
    return Query(path=media["path"], language=language, kind=lib["kind"], title=media["title"], year=media["year"],
                 series=media["series"], season=media["season"], episode=media["episode"],
                 hearing_impaired=everything or bool(lib["allow_hearing_impaired"]), forced=everything)


def find_match(sources: list, media: dict, lib: dict, language: str, wav: Path, tmp: Path, ffmpeg: str, vad: str,
               budget: Budget, register=None, check: Callable[[], None] = lambda: None) -> Pick:
    """Search each source in turn for a subtitle that passes the sync checks."""
    query, problems = query_for(media, lib, language), {}

    def search():
        for source in sources:
            try:
                for c in source.search(query):
                    yield source, c
                    if source.id in problems:
                        break
            except (ProviderError, secrets.SecretStoreError) as e:
                problems[source.id] = str(e)
    return first_match(search(), [s.name for s in sources], problems, wav, tmp, ffmpeg, vad, budget, register, check)


def first_match(offers: Iterable[tuple], names: list[str], problems: dict[str, str], wav: Path, tmp: Path,
                ffmpeg: str, vad: str, budget: Budget, register=None,
                check: Callable[[], None] = lambda: None) -> Pick:
    """Return the first of ``offers`` (source, candidate) that fits, or raise ``NoMatch`` saying what was tried.

    ``problems`` collects why a source could not be used; its other candidates are then skipped."""
    tried: list[str] = []
    warnings: list[str] = []
    stopped = []
    for n, (source, c) in enumerate(offers):
        check()
        if source.id in problems:
            continue
        name = c.release or f"file {c.file_id}"
        try:
            if not source.cached(c):
                if budget.left <= 0:
                    stopped = ["download limit per title reached"]
                    break
                budget.left -= 1
            file = source.download(c)
        except (QuotaExhausted, NotConfigured, LoginFailed) as e:
            problems[source.id] = str(e)
            continue
        except (ProviderError, secrets.SecretStoreError, OSError) as e:
            tried.append(f"{name} ({e})")
            continue
        finally:
            if source.warning and source.warning not in warnings:
                warnings.append(source.warning)
        out = tmp / f"candidate-{c.language}-{n}.srt"
        check()
        try:
            r = subsync.sync(wav, file, out, ffmpeg, vad, register)
        except Exception as e:
            check()
            tried.append(f"{name} (could not be checked: {str(e)[:150]})")
            continue
        verdict, message = subsync.judge(r)
        if c.forced and r.cues < subsync.MIN_CUES:  # only a few foreign-language lines: nothing to compare
            r.offset_s, verdict, message = 0.0, "unchecked", "too few lines to compare with the speech"
        if verdict == "needs_review":
            tried.append(f"{name} (score {r.score:.0f}: {message})")
            continue
        final = tmp / f"picked-{c.language}.srt"
        subsync.write_srt(out if verdict == "shift" else file, final)
        return Pick(final, name, message, r, source, c, verdict, warnings)
    reason = f"no matching subtitle found on {' or '.join(names) or 'any site'}"
    if why := "; ".join(dict.fromkeys([*problems.values(), *stopped])):
        reason += f": {why}"
    raise NoMatch(reason + (f". Tried {len(tried)}: " + "; ".join(tried) if tried else "")
                  + "".join(f". {w}" for w in warnings))
