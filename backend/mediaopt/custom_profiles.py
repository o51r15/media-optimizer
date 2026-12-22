"""Profiles made by the user: checking, storing, and reading HandBrake GUI presets.

A custom profile has the same shape as a built-in one (see profiles.py), so the rest of
the app does not need to know the difference.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import profiles
from .db import Database
from .subtitles import parse_language

QUALITY_MAX = {"hevc": 51, "h264": 51, "av1": 63}
HEIGHTS = (480, 576, 720, 1080, 1440, 2160)


class ProfileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=60)
    description: str = Field("", max_length=300)
    codec: Literal["hevc", "av1", "h264"] = "hevc"
    encoder: str = Field("auto", max_length=40)  # auto | cpu | a graphics encoder
    quality: float = Field(22, ge=1, le=63)
    hw_quality: float = Field(26, ge=1, le=63)
    encoder_preset: Literal["slowest", "slower", "slow", "medium", "fast", "faster", "veryfast"] = "medium"
    bit_depth: Literal[8, 10] = 10
    max_height: int | None = None
    max_width: int | None = Field(None, ge=320, le=7680, multiple_of=2)
    crop_mode: Literal["auto", "conservative", "none"] = "conservative"
    hdr: Literal["keep", "skip"] = "keep"
    audio: Literal["keep", "convert_lossless"] = "keep"
    audio_encoder: Literal["eac3", "av_aac"] = "eac3"
    audio_bitrate: Literal[256, 384, 448, 640] = 640
    audio_languages: list[str] = Field(default_factory=list, max_length=30)  # empty: all
    subtitle_languages: list[str] = Field(default_factory=list, max_length=30)
    keep_chapters: bool = True
    container: Literal["av_mkv", "av_mp4"] = "av_mkv"
    min_savings_pct: float | None = Field(None, ge=0, le=95)
    decoding: Literal["auto", "gpu", "cpu"] = "auto"

    @field_validator("name", "description")
    @classmethod
    def _trim(cls, v: str) -> str:
        return " ".join(v.split())

    @field_validator("audio_languages", "subtitle_languages")
    @classmethod
    def _languages(cls, codes: list[str]) -> list[str]:
        out = []
        for c in codes:
            code = parse_language(c.strip())
            if not code:
                raise ValueError(f"unknown language {c!r}")
            out.append(code)
        return list(dict.fromkeys(out))

    @model_validator(mode="after")
    def _combinations(self):
        if not self.name:
            raise ValueError("give the profile a name")
        if self.max_height is not None and self.max_height not in HEIGHTS:
            raise ValueError(f"maximum height must be one of {', '.join(map(str, HEIGHTS))}")
        if max(self.quality, self.hw_quality) > QUALITY_MAX[self.codec]:
            raise ValueError(f"quality can be at most {QUALITY_MAX[self.codec]} for this format")
        if self.codec == "h264" and self.bit_depth == 10:
            raise ValueError("most players cannot play 10-bit H.264; choose 8-bit, or H.265 or AV1")
        if self.bit_depth == 8 and self.hdr == "keep":
            raise ValueError("HDR needs 10-bit colour; choose 10-bit, or set HDR videos to be left alone")
        if self.encoder not in ("auto", "cpu") and self.encoder not in profiles.gpu_encoders(self.codec,
                                                                                            self.bit_depth):
            raise ValueError(f"{self.encoder} cannot make this format at {self.bit_depth}-bit")
        return self


def build(p: ProfileIn) -> dict:
    """The profile as the rest of the app uses it."""
    d = p.model_dump()
    d["cpu_encoder"] = profiles.CPU_ENCODERS[p.codec, p.bit_depth]
    d["bpp"] = profiles.estimated_bpp(d)
    return d


def warnings(p: ProfileIn) -> list[str]:
    out = []
    if p.container == "av_mp4":
        out.append("MP4 cannot hold picture subtitles (Blu-ray and DVD). Videos with those are set aside for review.")
        out.append("Synced subtitle tracks are added to MKV files only.")
        if p.audio == "keep":
            out.append("TrueHD and DTS-HD sound in MP4 does not play on many devices. Consider shrinking it.")
    if p.codec == "av1":
        out.append("Older TVs and streaming boxes cannot play AV1, so Plex may have to convert it while you watch.")
    if p.audio == "convert_lossless":
        out.append("Lossless sound becomes 5.1 at most, so 7.1 and Atmos are reduced.")
    if p.audio_languages:
        out.append("Audio in other languages is left out of the new file. Tracks without a language are kept, and "
                   "if no track matches, all are kept.")
    if p.subtitle_languages:
        out.append("Subtitles in other languages are left out of the new file. Tracks without a language are kept.")
    if p.bit_depth == 8:
        out.append("HDR videos are not converted with this profile.")
    return out


# ---- storage ----------------------------------------------------------------
def _check_name(db: Database, name: str, key: str | None = None) -> None:
    for p in profiles.list_profiles(db):
        if p["key"] != key and p["name"].casefold() == name.casefold():
            raise ValueError(f"there is already a profile named {p['name']!r}")


def create(db: Database, p: ProfileIn) -> dict:
    _check_name(db, p.name)
    try:
        cur = db.execute("INSERT INTO profiles(name, data) VALUES (?,?)", (p.name, p.model_dump_json()))
    except sqlite3.IntegrityError:
        raise ValueError(f"there is already a profile named {p.name!r}") from None
    return profiles.get(f"custom_{cur.lastrowid}", db)


def once(db: Database, p: ProfileIn) -> str:
    """Keep settings that are used for one conversion, and return the key for the job. Not listed as a profile."""
    own = p.encoder not in ("auto", "cpu")
    number = f"{p.hw_quality if own else p.quality:g}"
    p = p.model_copy(update={"description": "", "name": f"Custom ({profiles.FORMAT_NAMES[p.codec]}, "
                                                        f"{profiles.quality_scale(p.encoder)} {number})"})
    data = p.model_dump_json()
    db.execute("INSERT OR IGNORE INTO once_settings(data) VALUES (?)", (data,))
    return f"once_{db.one('SELECT id FROM once_settings WHERE data=?', (data,))['id']}"


def _row_id(db: Database, key: str) -> int:
    if key.startswith("once_"):
        raise KeyError(key)
    if key in profiles.BUILTIN_PROFILES:
        raise ValueError("built-in profiles cannot be changed; duplicate it instead")
    profiles.get(key, db)  # KeyError if unknown
    return int(key.removeprefix("custom_"))


def update(db: Database, key: str, p: ProfileIn) -> dict:
    rid = _row_id(db, key)
    _check_name(db, p.name, key)
    db.execute("UPDATE profiles SET name=?, data=? WHERE id=?", (p.name, p.model_dump_json(), rid))
    return profiles.get(key, db)


def delete(db: Database, key: str) -> None:
    rid = _row_id(db, key)
    with db.tx() as c:
        used = [r["name"] for r in c.execute("SELECT name FROM libraries WHERE profile=?", (key,))]
        if used:
            raise ValueError(f"still used by {', '.join(used)}; choose another profile there first")
        # A job waiting for approval is already converted and no longer needs its profile.
        if c.execute("SELECT 1 FROM jobs WHERE (profile=? OR profile LIKE ?) AND status IN "
                     "('queued','preparing','converting','verifying')", (key, f"{key}@%")).fetchone():
            raise ValueError("still used by a conversion in the queue")
        c.execute("DELETE FROM profiles WHERE id=?", (rid,))


def load(data: str) -> dict:
    return build(ProfileIn.model_validate_json(data))


# ---- HandBrake GUI presets --------------------------------------------------
_CODECS = {"h265": "hevc", "x265": "hevc", "h264": "h264", "x264": "h264", "av1": "av1"}
_CROP = {0: "auto", 1: "conservative", 2: "none"}
_FILTERS = {"PictureDenoiseFilter": "noise reduction", "PictureSharpenFilter": "sharpening",
            "PictureDeblockPreset": "deblocking", "PictureDetelecine": "detelecine"}


def _speed(encoder: str, preset: str) -> str:
    if "svt" in encoder:
        try:
            n = int(preset)
        except ValueError:
            return "medium"
        return ("slower" if n <= 3 else "slow" if n <= 5 else "medium" if n <= 7 else "fast" if n == 8
                else "faster" if n == 9 else "veryfast")
    return {"placebo": "slower", "veryslow": "slower", "slowest": "slower", "slower": "slower", "slow": "slow",
            "quality": "slow", "medium": "medium", "balanced": "medium", "fast": "fast", "speed": "fast",
            "faster": "faster", "veryfast": "veryfast", "superfast": "veryfast", "ultrafast": "veryfast",
            "fastest": "veryfast"}.get(preset, "medium")


def from_handbrake(preset: dict) -> dict:
    """Turn one GUI preset into profile values, with a note for everything that will differ."""
    notes: list[str] = []
    encoder = str(preset.get("VideoEncoder") or "")
    codec = next((c for word, c in _CODECS.items() if word in encoder), None)
    if not codec:
        codec = "hevc"
        notes.append(f"Video format {encoder or 'unknown'} is not supported; H.265 was chosen.")
    depth = 10 if codec != "h264" and "10bit" in encoder else 8
    if codec == "h264" and "10bit" in encoder:
        notes.append("10-bit H.264 was changed to 8-bit.")
    if "12bit" in encoder:
        depth = 10
        notes.append("12-bit was changed to 10-bit.")
    p: dict = {
        "name": str(preset.get("PresetName") or "Imported preset")[:60],
        "description": str(preset.get("PresetDescription") or "")[:300],
        "codec": codec, "bit_depth": depth, "hdr": "keep" if depth == 10 else "skip", "encoder": "cpu",
        "encoder_preset": _speed(encoder, str(preset.get("VideoPreset") or "")),
        "keep_chapters": bool(preset.get("ChapterMarkers", True)),
        "container": "av_mp4" if "mp4" in str(preset.get("FileFormat")).lower() else "av_mkv",
    }
    hardware = any(t in encoder for t in ("nvenc", "qsv", "vce", "vcn", "mf_", "vt_"))
    if hardware:
        if encoder in profiles.gpu_encoders(codec, depth):
            p["encoder"] = encoder
        else:
            p["encoder"] = "auto"
            notes.append(f"Encoder {encoder} is not supported; it is chosen automatically.")
    p.update(profiles.DEFAULT_QUALITY[codec])
    slider = preset.get("VideoQualitySlider")
    if preset.get("VideoQualityType") == 2 and isinstance(slider, int | float) and 1 <= slider <= QUALITY_MAX[codec]:
        p["hw_quality" if hardware else "quality"] = slider
    else:
        notes.append("The preset has no constant quality value this app can use, so a usual value was chosen.")
    width = preset.get("PictureWidth")
    if type(width) is int and 320 <= width <= 7680:
        p["max_width"] = width - width % 2
    height = preset.get("PictureHeight")
    if isinstance(height, int) and 0 < height < 4320:
        p["max_height"] = min((h for h in HEIGHTS if h >= height), default=None)
        if p["max_height"] != height:
            notes.append(f"The maximum height {height} was changed to {p['max_height'] or 'no limit'}.")
    crop = preset.get("PictureCropMode", 0)
    p["crop_mode"] = _CROP.get(crop, "conservative")
    if crop not in _CROP:
        notes.append("Custom cropping is not supported; black bars are cropped carefully instead.")

    audio = preset.get("AudioList") or []
    first = str(audio[0].get("AudioEncoder", "")) if audio and isinstance(audio[0], dict) else ""
    if first and not first.startswith("copy"):
        p["audio"], p["audio_encoder"] = "convert_lossless", "av_aac" if "aac" in first else "eac3"
        notes.append("Only lossless sound is converted. Other tracks are copied, because converting them again "
                     "would lower the quality.")
    if preset.get("AudioTrackSelectionBehavior") == "first":
        notes.append("The preset keeps one audio track. Here every track in the chosen languages is kept.")
    elif preset.get("AudioTrackSelectionBehavior") == "none":
        notes.append("The preset has no sound. Here audio is kept.")
    for ours, theirs in (("audio_languages", "AudioLanguageList"), ("subtitle_languages", "SubtitleLanguageList")):
        codes = [parse_language(str(c)) for c in preset.get(theirs) or [] if c not in ("any", "und")]
        p[ours] = list(dict.fromkeys(c for c in codes if c))
    if preset.get("SubtitleTrackSelectionBehavior") in ("none", "first"):
        notes.append("Subtitles in the chosen languages are kept as tracks, and none are burned into the picture.")
    if str(preset.get("VideoFramerate") or "auto") not in ("auto", "0", "same as source"):
        notes.append("The frame rate limit was left out; videos keep their own frame rate.")
    used = [label for key, label in _FILTERS.items() if str(preset.get(key) or "off") != "off"]
    if used:
        notes.append(f"Picture filters were left out: {', '.join(used)}.")
    if preset.get("VideoOptionExtra") or preset.get("VideoTune"):
        notes.append("Extra encoder options and tuning were left out.")
    p["decoding"] = "auto"
    return {"profile": p, "notes": notes}


def read_presets(content: object) -> list[dict]:
    """Every preset in an exported file, as ``{"profile": …, "notes": […]}``."""
    found: list[dict] = []

    def walk(items: object, depth: int) -> None:
        if not isinstance(items, list) or depth > 10:
            return
        for p in items:
            if not isinstance(p, dict):
                continue
            if p.get("Folder") or p.get("ChildrenArray"):
                walk(p.get("ChildrenArray"), depth + 1)
            elif p.get("PresetName") and p.get("VideoEncoder") and len(found) < 200:
                found.append(from_handbrake(p))
    if isinstance(content, dict):
        walk(content.get("PresetList"), 0)
    if not found:
        raise ValueError("no HandBrake presets were found in this file; export one from HandBrake as a .json file")
    return json.loads(json.dumps(found))
