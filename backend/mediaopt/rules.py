"""Eligibility rules and size estimates (spec §10, §13).

Estimates are heuristics and are always presented as estimates. Actual
savings are only ever reported from measured output files.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from . import converted, tracks
from .engines import dynamic_hdr, handbrake
from .engines.ffprobe import AudioTrack, SubtitleTrack

# Rough per-track audio bitrates (bit/s) used only to split a file's total
# bitrate into video and audio when ffprobe has no per-stream figure.
_AUDIO_BPS = {
    "truehd": 3_000_000, "dts": 1_500_000, "flac": 1_200_000, "pcm_s16le": 1_536_000,
    "pcm_s24le": 2_304_000, "eac3": 768_000, "ac3": 448_000, "aac": 192_000,
    "opus": 128_000, "mp3": 192_000, "vorbis": 160_000,
}
# Codecs as efficient as our targets: re-encoding only pays off when the source bitrate is generous.
_EFFICIENT = {"hevc", "av1", "vp9"}


@dataclass
class Decision:
    eligible: bool
    status: str  # eligible | skipped | review_required
    reason: str
    est_size_bytes: int | None = None
    kind: str = ""  # why it is left out, for the pages: see MEANING in frontend/src/components/Status.tsx


def converted_bps(profile: dict, channels: int | None) -> int:
    return handbrake.audio_kbps(profile, channels) * 1000


def audio_bps(audio_codecs: list[str]) -> int:
    return sum(_AUDIO_BPS.get(c.split(":")[0], 448_000) for c in audio_codecs)


def _tracks(media: dict) -> tuple[list[AudioTrack], list[SubtitleTrack]]:
    """The tracks found by the scan; from the plain codec list if there are no details."""
    d = json.loads(media.get("probe_json") or "{}")
    if "audio" in d:
        return [AudioTrack(**a) for a in d["audio"]], [SubtitleTrack(**s) for s in d.get("subtitles", [])]
    codecs = [c for c in (media.get("audio_codecs") or "").split(",") if c]
    return [AudioTrack(c, None, None, None, False) for c in codecs], []


def estimate_size(media: dict, profile: dict) -> int | None:
    dur, size = media.get("duration_s"), media.get("size_bytes")
    w, h, fps = media.get("width"), media.get("height"), media.get("fps") or 24.0
    if not dur or not size or not w or not h or not profile.get("convert", True):
        return None
    max_w, max_h = handbrake.size_limit(profile)
    scale = min(1.0, (max_w or w) / w, (max_h or h) / h)
    w, h = int(w * scale), int(h * scale)
    audio, _ = _tracks(media)
    a_bps = audio_bps([a.codec for a in audio])
    kept = tracks.choose_audio(profile, audio)
    out_a_bps = audio_bps([audio[c.index].codec for c in kept if not c.convert]) \
        + sum(converted_bps(profile, audio[c.index].channels) for c in kept if c.convert)
    total_bps = media.get("bitrate") or int(size * 8 / dur)
    src_video_bps = max(total_bps - a_bps, int(total_bps * 0.3))
    fps = fps if 0 < fps <= 240 else 24.0
    target_video_bps = profile_bps = w * h * fps * profile.get("bpp", 0.042)
    efficient = (media.get("video_codec") or "").lower() in _EFFICIENT
    if efficient:
        # At or below the target bits per pixel there is little left to gain: assume ~10%. High-bitrate
        # sources (e.g. 4K remuxes) do reach the target, so they are not capped.
        target_video_bps = min(target_video_bps, src_video_bps * 0.9)
    est_video_bps = min(src_video_bps, target_video_bps)
    if efficient and profile.get("codec") == "h264":  # an older format needs more room for the same picture
        est_video_bps = min(profile_bps, src_video_bps * 1.5)
    return int((est_video_bps + min(a_bps, out_a_bps)) * dur / 8)


def evaluate(media: dict, library: dict, profile: dict, ending: str = converted.DEFAULT_SUFFIX) -> Decision:
    """``ending``: how the names of converted copies end."""
    if not profile.get("convert", True):
        return Decision(False, "skipped", "profile is 'Original' (no conversion)", kind="no_convert")
    if converted.describe(media, ending):
        return Decision(False, "skipped", "already converted", kind="converted")
    if media.get("probe_error"):
        return Decision(False, "review_required", f"could not analyse file: {media['probe_error'][:200]}",
                        kind="unreadable")
    if (media.get("hdr") or "").startswith("DV"):
        # Judged as if a graphics card converts it, which can keep less than the processor can.
        encoder = {"hevc": "nvenc_h265_10bit"}.get(profile.get("codec"), "nvenc_av1_10bit")
        if library.get("hardware") == "cpu" or profile.get("encoder") == "cpu":
            encoder = profile.get("cpu_encoder", "x265_10bit")
        if media["hdr"] == "DV":
            why = "the video has no normal HDR picture"
        elif profile.get("keep_dynamic_hdr", True):
            why = dynamic_hdr.lost_because(profile, encoder, media.get("video_codec"), media.get("width"),
                                           media.get("height"))
        else:
            why = None  # the user does not need it
        if why:
            return Decision(False, "review_required", f"Dolby Vision would be lost: {why}", kind="dolby_vision")
    problem = tracks.conflict(profile, media.get("hdr"), _tracks(media)[1])
    if problem:
        return Decision(False, "review_required", problem, kind="profile")
    if media.get("optimized_profile") == profile.get("key"):
        return Decision(False, "skipped", "already optimised with this profile", kind="converted")
    if media.get("size_bytes", 0) < library.get("min_size_bytes", 0):
        return Decision(False, "skipped", "below the library's minimum file size", kind="small_file")
    est = estimate_size(media, profile)
    if est is None:
        return Decision(False, "review_required", "missing duration/resolution; cannot estimate", kind="unreadable")
    pct = 100.0 * (1 - est / media["size_bytes"])
    if est >= media["size_bytes"]:
        return Decision(False, "skipped", "no space saving expected", est, "small_gain")
    return Decision(True, "eligible", f"estimated savings {pct:.0f}%", est)
