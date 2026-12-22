"""FFprobe adapter: run ffprobe and normalise its JSON into a flat MediaInfo."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from functools import lru_cache

from .. import converted
from . import find_executable

PROBE_ARGS = [
    "-v", "error", "-print_format", "json",
    "-show_format", "-show_streams", "-show_chapters",
]


class ProbeError(RuntimeError):
    pass


@dataclass
class AudioTrack:
    codec: str
    profile: str | None
    channels: int | None
    language: str | None
    default: bool
    title: str | None = None
    forced: bool = False


@dataclass
class SubtitleTrack:
    codec: str
    language: str | None
    forced: bool
    default: bool
    title: str | None = None
    hearing_impaired: bool = False
    commentary: bool = False


@dataclass
class MediaInfo:
    container: str | None = None
    duration_s: float | None = None
    bitrate: int | None = None
    size_bytes: int | None = None
    video_codec: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    bit_depth: int | None = None
    pix_fmt: str | None = None
    color_transfer: str | None = None
    color_primaries: str | None = None
    hdr: str | None = None  # None | HDR10 | HDR10+ | HLG | DV | DV+HDR10
    audio: list[AudioTrack] = field(default_factory=list)
    subtitles: list[SubtitleTrack] = field(default_factory=list)
    chapter_count: int = 0
    video_stream_count: int = 0
    converted: tuple[str, str] | None = None  # (date, profile) if this app made the file

    @property
    def resolution(self) -> str | None:
        if not self.width or not self.height:
            return None
        # Classify by width as well so scope/cropped films (1920x800) still read as 1080p.
        w, h = self.width, self.height
        if w >= 3200 or h >= 1800:
            return "2160p"
        if w >= 1800 or h >= 1000:
            return "1080p"
        if w >= 1200 or h >= 700:
            return "720p"
        if h >= 560:
            return "576p"
        if h >= 460:
            return "480p"
        return "SD"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["resolution"] = self.resolution
        return d


def _ratio(s: str | None) -> float | None:
    try:
        v = float(Fraction(str(s)))
        return round(v, 6) if math.isfinite(v) and v > 0 else None
    except (ValueError, OverflowError, ZeroDivisionError):
        return None


def _int(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _bit_depth(stream: dict) -> int | None:
    raw = _int(stream.get("bits_per_raw_sample"))
    if raw:
        return raw
    pf = stream.get("pix_fmt") or ""
    m = re.search(r"(?:p[024]?|gray|gbrp)(9|10|12|14|16)(?:le|be)?$", pf)
    if m:
        return int(m.group(1))
    return 8 if pf else None


def _detect_hdr(stream: dict) -> str | None:
    side = stream.get("side_data_list") or []
    kinds = {str(s.get("side_data_type", "")).lower() for s in side}
    dv = any("dovi" in k or "dolby vision" in k for k in kinds)
    plus = any("2094-40" in k or "hdr10+" in k or "dynamic metadata" in k for k in kinds)
    transfer = (stream.get("color_transfer") or "").lower()
    if dv:
        return {"smpte2084": "DV+HDR10", "arib-std-b67": "DV+HLG"}.get(transfer, "DV")
    if transfer == "smpte2084":
        return "HDR10+" if plus else "HDR10"
    if transfer == "arib-std-b67":
        return "HLG"
    return None


def parse_probe(data: dict) -> MediaInfo:
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    info = MediaInfo(
        container=(fmt.get("format_name") or "").split(",")[0] or None,
        duration_s=_ratio(fmt.get("duration")),
        bitrate=_int(fmt.get("bit_rate")),
        size_bytes=_int(fmt.get("size")),
        chapter_count=len(data.get("chapters") or []),
        converted=converted.read_tag(fmt.get("tags")),
    )
    videos = [
        s for s in streams
        if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")
    ]
    info.video_stream_count = len(videos)
    if videos:
        v = videos[0]
        info.video_codec = v.get("codec_name")
        info.width = _int(v.get("width"))
        info.height = _int(v.get("height"))
        info.fps = next((r for k in ("avg_frame_rate", "r_frame_rate") if (r := _ratio(v.get(k))) and r <= 240),
                        None)
        info.pix_fmt = v.get("pix_fmt")
        info.bit_depth = _bit_depth(v)
        info.color_transfer = v.get("color_transfer")
        info.color_primaries = v.get("color_primaries")
        info.hdr = _detect_hdr(v)
    for s in streams:
        tags = s.get("tags") or {}
        disp = s.get("disposition") or {}
        if s.get("codec_type") == "audio":
            info.audio.append(AudioTrack(
                codec=s.get("codec_name") or "unknown",
                profile=s.get("profile"),
                channels=_int(s.get("channels")),
                language=tags.get("language"),
                default=bool(disp.get("default")),
                title=tags.get("title"),
                forced=bool(disp.get("forced")),
            ))
        elif s.get("codec_type") == "subtitle":
            info.subtitles.append(SubtitleTrack(
                codec=s.get("codec_name") or "unknown",
                language=tags.get("language"),
                forced=bool(disp.get("forced")),
                default=bool(disp.get("default")),
                title=tags.get("title") or tags.get("name"),  # MP4 files use "name"
                hearing_impaired=bool(disp.get("hearing_impaired")),
                commentary=bool(disp.get("comment")),
            ))
    return info


def probe(path: str, ffprobe: str | None = None, timeout: int = 120) -> tuple[MediaInfo, dict]:
    exe = find_executable("ffprobe", ffprobe)
    if not exe:
        raise ProbeError("ffprobe not found")
    try:
        proc = subprocess.run(
            [exe, *PROBE_ARGS, path], capture_output=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired as e:
        raise ProbeError(f"ffprobe timed out after {timeout}s") from e
    except OSError as e:
        raise ProbeError(f"could not start ffprobe: {e}") from e
    if proc.returncode != 0:
        raise ProbeError(proc.stderr.decode(errors="replace").strip()[:2000] or "ffprobe failed")
    try:
        data = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as e:
        raise ProbeError(f"unreadable ffprobe output: {e}") from e
    info = parse_probe(data)
    if not info.video_stream_count:
        raise ProbeError("no video stream")
    err = proc.stderr.decode(errors="replace").strip()
    if err:
        # ffprobe can exit 0 on damaged files (e.g. truncated MKV) while logging errors.
        # Treat any error-level output as damage so the file is flagged for review.
        raise ProbeError(f"file reports errors: {err[:500]}")
    return info, data


def hdr_static_metadata(path: str, ffprobe: str | None = None, timeout: int = 120) -> dict[str, float]:
    """Mastering display and MaxCLL/MaxFALL values from the first video frame ({} if absent or unreadable).

    Read from a frame because files often carry these only in the video stream, not the container.
    """
    exe = find_executable("ffprobe", ffprobe)
    if not exe:
        return {}
    try:
        proc = subprocess.run([exe, "-v", "error", "-print_format", "json", "-select_streams", "V:0",
                               "-read_intervals", "%+#1", "-show_frames", path],
                              capture_output=True, timeout=timeout, check=False)
        frames = json.loads(proc.stdout.decode("utf-8", errors="replace")).get("frames") or []
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return {}
    out: dict[str, float] = {}
    for side in (frames[0].get("side_data_list") or []) if frames else []:
        if side.get("side_data_type") in ("Mastering display metadata", "Content light level metadata"):
            for key, val in side.items():
                if key != "side_data_type":
                    try:
                        out[key] = float(Fraction(str(val)))
                    except (ValueError, ZeroDivisionError):
                        pass
    return out


def version(ffprobe: str | None = None) -> str | None:
    exe = find_executable("ffprobe", ffprobe)
    try:
        return _version(exe, os.stat(exe).st_mtime_ns) if exe else None
    except OSError:
        return None


@lru_cache(maxsize=8)
def _version(exe: str, modified: int) -> str | None:
    """Asked for every few seconds by the pages and the tray icon, so the program runs once per copy of it."""
    try:
        out = subprocess.run([exe, "-version"], capture_output=True, timeout=15).stdout.decode(errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"version\s+(\S+)", out)
    return m.group(1) if m else None
