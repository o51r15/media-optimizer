"""What every place to find subtitles has in common.

A source is an object with

* ``id``, ``name`` and ``automatic``: whether conversions may use it without being asked,
* ``ready``: set up, and not refused,
* ``search(query)``: yields ``Candidate`` objects, best first,
* ``cached(candidate)`` and ``download(candidate)``: the path of a text subtitle in UTF-8,
* ``warning``: something the user must know about the last download, or an empty text.

Only text subtitles are offered. Picture formats (idx/sub, sup) are left out everywhere.
"""

from __future__ import annotations

import codecs
import os
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import pysubs2

MAX_SUBTITLE_BYTES = 5 * 1024 * 1024
TEXT_FILES = (".srt", ".ass", ".ssa", ".vtt")  # .sub is left out: it is usually the picture format

# Older files are often not in UTF-8. The usual encoding of each language; others use cp1252.
_OLD_ENCODINGS = {
    **dict.fromkeys(("rus", "ukr", "bul", "mkd"), "cp1251"),
    **dict.fromkeys(("pol", "ces", "slk", "hun", "slv", "hrv", "bos", "ron", "sqi", "srp"), "cp1250"),
    **dict.fromkeys(("ara", "fas"), "cp1256"), **dict.fromkeys(("lit", "lav", "est"), "cp1257"),
    "ell": "cp1253", "tur": "cp1254", "heb": "cp1255", "vie": "cp1258", "tha": "cp874", "jpn": "cp932",
    "kor": "cp949", "zho": "gb18030",
}


class ProviderError(RuntimeError):
    pass


class NotConfigured(ProviderError):
    pass


class LoginFailed(ProviderError):
    pass


class QuotaExhausted(ProviderError):
    pass


class UnusableFile(ProviderError):
    """This one subtitle cannot be used; the source itself works."""


@dataclass
class Query:
    """What is known about a video."""

    path: str
    language: str  # ISO 639-2
    kind: str = "movies"
    title: str | None = None
    year: int | None = None
    series: str | None = None
    season: int | None = None
    episode: int | None = None
    hearing_impaired: bool = False  # also versions for the hard of hearing
    forced: bool = False  # also tracks that only translate foreign-language scenes


@dataclass
class Candidate:
    file_id: int | str
    release: str
    hash_match: bool
    title_match: bool
    downloads: int
    rating: float
    source: str = "opensubtitles"
    language: str = ""
    hearing_impaired: bool = False
    forced: bool = False
    extra: dict = field(default_factory=dict)  # for the source itself

    @property
    def rank(self) -> tuple:
        return self.hash_match, self.title_match, self.downloads, self.rating


def decode(data: bytes, language: str) -> str:
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode(_OLD_ENCODINGS.get(language, "cp1252"), errors="replace")


def save_srt(data: bytes, extension: str, language: str, target: Path) -> Path:
    """Write a downloaded text subtitle as UTF-8 SRT. Refuses anything that is not one."""
    if len(data) > MAX_SUBTITLE_BYTES:
        raise UnusableFile("subtitle exceeds the download limit")
    text = decode(data, language)
    if re.search(r"(?i)<(?:!doctype\s+html|html|body|head)(?:\s|>)", text):
        raise UnusableFile("received an HTML page instead of a subtitle")
    try:
        subs = pysubs2.SSAFile.from_string(text)
    except Exception:
        raise UnusableFile("this is not a text subtitle") from None
    if not any(not e.is_comment for e in subs):
        raise UnusableFile("the subtitle is empty")
    if extension != ".srt" or subs.format != "srt":
        text = subs.to_string("srt")
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(f".{uuid.uuid4().hex}.part")
    try:
        part.write_text(text, encoding="utf-8", newline="")
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)
    return target


_SOURCES = {"disc": {"bluray", "bdrip", "brrip", "bdremux", "remux", "uhd", "blu"},
            "web": {"web", "webrip", "webdl", "amzn", "nf", "dsnp"}, "tv": {"hdtv", "pdtv"}, "dvd": {"dvd", "dvdrip"}}
_EDITIONS = {"extended", "unrated", "theatrical", "directors", "director", "imax", "remastered", "final"}
_SIZES = {"2160p", "1080p", "720p", "480p"}


def release_score(path: str, release: str) -> int:
    """How well the name of a subtitle fits the name of the video: source, edition, size and release group."""
    stem = os.path.splitext(re.split(r"[\\/]", path)[-1])[0].lower()
    ours, theirs = (set(re.findall(r"[a-z0-9]+", t)) for t in (stem, release.lower()))
    a, b = ({k for k, words in _SOURCES.items() if words & names} for names in (ours, theirs))
    score = 3 * bool(a & b) - bool(a and b and not a & b) + bool(ours & theirs & _SIZES)
    score += 2 * len(ours & theirs & _EDITIONS) - 2 * len((ours ^ theirs) & _EDITIONS)
    group = re.search(r"-([a-z0-9]{3,})\]?$", stem)
    return score + 3 * bool(group and group.group(1) in theirs)


# Words in release names that say the video, and so probably the subtitle, is for another language.
_SPOKEN = {"deu": {"german", "deutsch", "ger"}, "fra": {"french", "truefrench", "vff", "vostfr", "vf2"},
           "ita": {"italian", "ita"}, "spa": {"spanish", "castellano", "latino", "esp"}, "rus": {"russian", "rus"},
           "pol": {"polish", "pldub"}, "por": {"portuguese", "dublado", "legendado"}, "nld": {"dutch", "flemish"},
           "hin": {"hindi"}, "tam": {"tamil"}, "tel": {"telugu"}, "kor": {"korean"}, "jpn": {"japanese"},
           "zho": {"chinese", "mandarin", "cantonese"}, "tur": {"turkish"}, "hun": {"hungarian"}, "ces": {"czech"},
           "swe": {"swedish", "swesub"}, "dan": {"danish"}, "nor": {"norwegian"}, "fin": {"finnish"},
           "ara": {"arabic"}, "tha": {"thai"}, "vie": {"vietnamese"}, "ukr": {"ukrainian"}}
_CLEAR_MATCH = 4  # the same kind of source and size, or more


def other_language(query: Query, release: str) -> str | None:
    """The language a release name is for, if that is not the one wanted. Words of the video's own name do not count:
    The Italian Job is no Italian release."""
    words = set(re.findall(r"[a-z0-9]+", release.lower()))
    words -= set(re.findall(r"[a-z0-9]+", " ".join((os.path.basename(re.sub(r"\\", "/", query.path)),
                                                   query.title or "", query.series or "")).lower()))
    named = [code for code, names in _SPOKEN.items() if names & words]
    if not named or query.language in named or query.language == "eng" and "english" in words:
        return None
    return named[0]


def matching(found: list[Candidate], query: Query) -> list[bool]:
    """Which names fit the name of the video best, if any fits it clearly."""
    scores = [99 if c.hash_match else -99 if other_language(query, c.release) else release_score(query.path, c.release)
              for c in found]
    top = max(scores, default=0)
    return [s == top >= _CLEAR_MATCH for s in scores]


def best_first(found: list[Candidate], query: Query, prefer_hearing_impaired: bool = False) -> list[Candidate]:
    return sorted(found, reverse=True, key=lambda c: (
        not c.forced, not other_language(query, c.release),
        prefer_hearing_impaired or not c.hearing_impaired, c.hash_match, c.title_match,
        release_score(query.path, c.release), c.downloads, c.rating))
