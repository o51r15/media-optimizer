"""Which audio and subtitle tracks a profile keeps, and which audio it converts."""

from __future__ import annotations

import re
from collections.abc import Sequence
from copy import copy
from dataclasses import dataclass

from .engines.ffprobe import AudioTrack, MediaInfo, SubtitleTrack
from .langcodes import _lang

PICTURE_SUBTITLES = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"}
MANY_SUBTITLES = 6  # with more than this, the Convert screen suggests keeping only the user's languages
_SAME = {"nob": "nor", "nno": "nor", "cmn": "zho", "yue": "zho"}  # for someone who picks Norwegian or Chinese
_LOSSLESS = {"truehd", "mlp", "flac", "alac"}


@dataclass
class AudioChoice:
    index: int  # 0-based position among the file's audio tracks
    convert: bool


def is_lossless(codec: str, profile: str | None) -> bool:
    if codec == "dts":
        return bool(profile) and ("HD MA" in profile.upper() or "MASTER AUDIO" in profile.upper())
    return codec in _LOSSLESS or codec.startswith("pcm_")


def _wanted(language: str | None, languages: list[str]) -> bool:
    return not languages or in_languages(language, languages)


def choose_audio(profile: dict, audio: Sequence[AudioTrack]) -> list[AudioChoice]:
    languages = profile.get("audio_languages") or []
    kept = [i for i, a in enumerate(audio) if _wanted(a.language, languages)]
    if not kept:  # never make a silent film
        kept = list(range(len(audio)))
    convert = profile.get("audio") == "convert_lossless"
    return [AudioChoice(i, convert and is_lossless(audio[i].codec, audio[i].profile)) for i in kept]


def is_forced(s: SubtitleTrack) -> bool:
    """Only translates foreign-language scenes."""
    return s.forced or bool(re.search(r"\bforced\b", s.title or "", re.I))


def in_languages(language: str | None, languages: Sequence[str]) -> bool:
    """Whether a subtitle may be in one of the languages. One without a language tag may be in any."""
    def same(code: str | None) -> str:
        return _SAME.get(_lang(code), _lang(code))
    return _lang(language) == "und" or same(language) in {same(x) for x in languages}


def subtitle_choice(choice: dict | None, library_mode: str, languages: Sequence[str], count: int) -> dict:
    """The choice for one video with ``count`` subtitle tracks, ready for ``decide_subtitles``.

    None follows the library. "auto" does too, but keeps only the user's languages when there are many tracks."""
    if choice is None:
        choice = {"mode": library_mode}
    elif choice["mode"] == "auto":
        choice = {"mode": "languages" if library_mode == "keep" and count > MANY_SUBTITLES else library_mode}
    return {"languages": list(languages), **choice} if choice["mode"] == "languages" else choice


def decide_subtitles(profile: dict, subtitles: Sequence[SubtitleTrack], choice: dict,
                     added: Sequence[str | None] = ()) -> tuple[list[int], list[int]]:
    """Which subtitle tracks the converted file keeps, and which of those only because nothing replaces them.

    ``choice``: {"mode": "keep" | "text" | "languages" | "choose", "keep": track numbers, "confirmed": bool,
    "languages": codes}. The last subtitle in a language stays unless one is ``added`` in that language or the user
    confirmed. With "languages", that is about those languages only, and a file that has nothing in them keeps all its
    tracks. Forced tracks go only if the user chose so."""
    base = choose_subtitles({**profile, "subtitle_indexes": None}, subtitles)
    if choice["mode"] == "text":
        keep = [i for i in base if subtitles[i].codec not in PICTURE_SUBTITLES or is_forced(subtitles[i])]
    elif choice["mode"] == "languages":
        mine = choice["languages"]
        keep = [i for i in base if is_forced(subtitles[i]) or in_languages(subtitles[i].language, mine)]
        if any(not is_forced(subtitles[i]) for i in keep) or any(in_languages(x, mine) for x in added):
            return keep, []
        return base, [i for i in base if i not in keep]
    elif choice["mode"] == "choose":
        keep = [i for i in range(len(subtitles)) if i in choice["keep"]]
    else:
        return base, []
    have = {_lang(subtitles[i].language) for i in keep if not is_forced(subtitles[i])} | {_lang(x) for x in added}
    saved = [] if choice.get("confirmed") else [
        i for i in base if i not in keep and not is_forced(subtitles[i]) and _lang(subtitles[i].language) not in have]
    return sorted({*keep, *saved}), saved


def choose_subtitles(profile: dict, subtitles: Sequence[SubtitleTrack]) -> list[int]:
    if profile.get("subtitle_indexes") is not None:
        return profile["subtitle_indexes"]
    languages = profile.get("subtitle_languages") or []
    return [i for i, s in enumerate(subtitles) if _wanted(s.language, languages)]


def is_selective(profile: dict) -> bool:
    """False when every track is simply copied, as in all built-in profiles."""
    return bool(profile.get("audio_languages") or profile.get("subtitle_languages")
                or profile.get("audio") == "convert_lossless")


def mixdown(channels: int | None) -> tuple[str, int]:
    """HandBrake's name for the layout and its channel count. Its E-AC3 and AAC encoders stop at 5.1."""
    return {1: ("mono", 1), 2: ("stereo", 2)}.get(channels or 6, ("5point1", min(6, channels or 6)))


def expected(profile: dict, source: MediaInfo) -> MediaInfo:
    """The source as it should look after conversion, for comparing with the result."""
    if not is_selective(profile) and profile.get("subtitle_indexes") is None:
        return source
    out = copy(source)
    out.audio = []
    for c in choose_audio(profile, source.audio):
        track = copy(source.audio[c.index])
        if c.convert:
            track.channels = mixdown(track.channels)[1]
        out.audio.append(track)
    out.subtitles = [source.subtitles[i] for i in choose_subtitles(profile, source.subtitles)]
    return out


def conflict(profile: dict, hdr: str | None, subtitles: Sequence[SubtitleTrack]) -> str | None:
    """Why this profile cannot convert this file properly, or None."""
    if hdr:
        if profile.get("hdr") == "skip":
            return "HDR video: this profile leaves HDR videos alone"
        if profile.get("codec") == "h264":
            return "HDR video: H.264 would lose the HDR colours; use H.265 or AV1"
        if "10bit" not in profile.get("cpu_encoder", ""):
            return "HDR source needs a 10-bit HDR-preserving profile"
    if profile.get("container") == "av_mp4" and any(
            subtitles[i].codec in PICTURE_SUBTITLES for i in choose_subtitles(profile, subtitles)):
        return "MP4 cannot hold this file's picture subtitles; use an MKV profile, or limit the subtitle languages"
    return None
