"""Built-in conversion profiles (spec §9).

Quality-based (constant quality) encoding throughout: no profile forces a file
to a target size. Values are starting points chosen to be conservative; they
are documented in docs/CONFIGURATION.md and will be tuned with VMAF testing.

``bpp`` is the bits-per-pixel-per-frame figure used only for the *estimate*
shown before conversion. It is a heuristic, always labelled as an estimate.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .db import Database

BUILTIN_PROFILES: dict[str, dict] = {
    "original": {
        "name": "Original", "description": "Do not convert.", "convert": False,
    },
    "maximum_quality": {
        "name": "Maximum Quality", "description": "Looks almost the same as the original. Largest files of these.",
        "codec": "hevc", "cpu_encoder": "x265_10bit", "quality": 18, "hw_quality": 20,
        "encoder_preset": "slow", "bpp": 0.075,
    },
    "high_quality": {
        "name": "High Quality", "description": "Hard to tell from the original, with more space saved.",
        "codec": "hevc", "cpu_encoder": "x265_10bit", "quality": 20, "hw_quality": 23,
        "encoder_preset": "slow", "bpp": 0.055,
    },
    "balanced": {
        "name": "Balanced", "description": "Good quality for everyday watching, with much smaller files.",
        "codec": "hevc", "cpu_encoder": "x265_10bit", "quality": 22, "hw_quality": 26,
        "encoder_preset": "medium", "bpp": 0.042,
    },
    "storage_saver": {
        "name": "Storage Saver", "description": "Smallest files. Fine detail can look softer.",
        "codec": "hevc", "cpu_encoder": "x265_10bit", "quality": 25, "hw_quality": 29,
        "encoder_preset": "medium", "bpp": 0.03,
    },
    "uhd_hdr": {
        "name": "4K HDR", "description": "For 4K HDR movies. Keeps the 4K picture and the HDR colours.",
        "codec": "hevc", "cpu_encoder": "x265_10bit", "quality": 21, "hw_quality": 24,
        "encoder_preset": "slow", "bpp": 0.045, "requires_10bit": True,
    },
    "movies_1080p": {
        "name": "1080p Movies", "description": "Shrinks 4K movies to 1080p. Smaller pictures keep their size.",
        "codec": "hevc", "cpu_encoder": "x265_10bit", "quality": 21, "hw_quality": 25,
        "encoder_preset": "medium", "max_height": 1080, "bpp": 0.045,
    },
    "tv_shows": {
        "name": "TV Shows", "description": "A bit smaller than Balanced, for shows with many episodes.",
        "codec": "hevc", "cpu_encoder": "x265_10bit", "quality": 23, "hw_quality": 27,
        "encoder_preset": "medium", "bpp": 0.038,
    },
    "animation": {
        "name": "Animation", "description": "For cartoons and anime. Keeps lines and flat colours clean.",
        "codec": "hevc", "cpu_encoder": "x265_10bit", "quality": 21, "hw_quality": 25,
        "encoder_preset": "medium", "tune": "animation", "bpp": 0.03,
    },
}

# Which HandBrake hardware encoder to use for a codec, per GPU family.
HW_ENCODERS = {
    "hevc": {"nvidia": "nvenc_h265_10bit", "intel": "qsv_h265_10bit", "amd": "vce_h265_10bit"},
    "h264": {"nvidia": "nvenc_h264", "intel": "qsv_h264", "amd": "vce_h264"},
    "av1": {"nvidia": "nvenc_av1_10bit", "intel": "qsv_av1_10bit", "amd": "vce_av1_10bit"},
}

_HW_ENCODERS_8BIT = {
    "hevc": ("nvenc_h265", "qsv_h265", "vce_h265"),
    "h264": ("nvenc_h264", "qsv_h264", "vce_h264"),
    "av1": ("nvenc_av1", "qsv_av1", "vce_av1"),
}
CPU_ENCODERS = {
    ("hevc", 8): "x265", ("hevc", 10): "x265_10bit", ("h264", 8): "x264",
    ("av1", 8): "svt_av1", ("av1", 10): "svt_av1_10bit",
}
# Usual starting points. The scales of the encoders are not comparable with each other.
DEFAULT_QUALITY = {
    "hevc": {"quality": 22, "hw_quality": 26},
    "h264": {"quality": 20, "hw_quality": 23},
    "av1": {"quality": 28, "hw_quality": 30},
}
# For estimates: bits per pixel at the usual quality, and how many steps halve it.
_BPP = {"hevc": (0.042, 5.5), "h264": (0.066, 6), "av1": (0.036, 9)}
_SPEED_BPP = {"slowest": 0.95, "slower": 0.96, "slow": 0.98, "medium": 1, "fast": 1.05, "faster": 1.1, "veryfast": 1.2}

DEFAULT_PROFILE = "balanced"
FORMAT_NAMES = {"hevc": "H.265", "h264": "H.264", "av1": "AV1"}
_QUALITY_MAX = {"hevc": 51, "h264": 51, "av1": 63}


def quality_scale(encoder: str) -> str:
    """What the quality number of this encoder is called."""
    return next((name for part, name in (("nvenc", "CQ"), ("qsv", "ICQ"), ("vce", "QP")) if part in encoder), "RF")


def gpu_encoders(codec: str, bit_depth: int) -> tuple[str, ...]:
    return tuple(HW_ENCODERS[codec].values()) if bit_depth == 10 else _HW_ENCODERS_8BIT[codec]


def estimated_bpp(profile: dict) -> float:
    """Heuristic, like the built-in figures. A custom profile that names a graphics encoder uses that quality."""
    codec = profile["codec"]
    base, step = _BPP[codec]
    which = "quality" if profile["encoder"] in ("auto", "cpu") else "hw_quality"
    steps = (DEFAULT_QUALITY[codec][which] - profile[which]) / step
    return round(base * 2 ** steps * _SPEED_BPP[profile["encoder_preset"]], 4)


def get(key: str, db: Database | None = None) -> dict:
    """A built-in profile, or a custom one when ``db`` is given."""
    p = _get(key, db)
    return p if keeps_dynamic_hdr(db) else {**p, "keep_dynamic_hdr": False}


def keeps_dynamic_hdr(db: Database | None) -> bool:
    """The setting "Keep Dolby Vision and HDR10+"."""
    row = db.one("SELECT value FROM settings WHERE key='keep_dynamic_hdr'") if db else None
    return not row or row["value"] != "false"


def _get(key: str, db: Database | None) -> dict:
    base, _, codec = key.partition("@")  # "balanced@av1": a profile in another format
    if codec:
        if codec not in FORMAT_NAMES:
            raise KeyError(f"unknown profile {key!r}")
        return _in_format(_get(base, db), codec)
    if key in BUILTIN_PROFILES:
        return {"key": key, "builtin": True, **BUILTIN_PROFILES[key]}
    kind, _, number = key.partition("_")
    if db and kind in ("custom", "once") and number.isdecimal():
        table = "profiles" if kind == "custom" else "once_settings"
        row = db.one(f"SELECT data FROM {table} WHERE id=?", (int(number),))
        if row:
            from .custom_profiles import load
            return {"key": key, "builtin": False, **load(row["data"])}
    raise KeyError(f"unknown profile {key!r}")


def list_profiles(db: Database | None = None) -> list[dict]:
    custom = db.query("SELECT id FROM profiles ORDER BY name COLLATE NOCASE") if db else []
    return [get(k, db) for k in BUILTIN_PROFILES] + [get(f"custom_{r['id']}", db) for r in custom]


def _in_format(p: dict, codec: str) -> dict:
    """The same profile in another video format, at about the same quality. The encoders' scales differ."""
    was = p.get("codec")
    if not was or was == codec:
        return p
    out = {**p, "key": f"{p['key']}@{codec}", "name": f"{p['name']} ({FORMAT_NAMES[codec]})", "codec": codec}
    ratio = _BPP[codec][1] / _BPP[was][1]
    for q in ("quality", "hw_quality"):
        value = round(DEFAULT_QUALITY[codec][q] + (p[q] - DEFAULT_QUALITY[was][q]) * ratio)
        out[q] = min(max(value, 1), _QUALITY_MAX[codec])
    out["bpp"] = round(p["bpp"] * _BPP[codec][0] / _BPP[was][0], 4)
    if codec == "h264":
        out["requires_10bit"] = False
        depth = 8  # most players cannot play 10-bit H.264
    elif was == "h264":
        depth = 10
        out.pop("hdr", None)  # only H.264 stood in the way of HDR
    else:
        depth = p.get("bit_depth", 10)
    out["bit_depth"], out["cpu_encoder"] = depth, CPU_ENCODERS[codec, depth]
    if p.get("encoder", "auto") not in ("auto", "cpu"):
        out["encoder"] = "auto"
    return out


def name_of(key: str, db: Database) -> str:
    try:
        return get(key, db)["name"]
    except KeyError:
        return "deleted profile"


def names(db: Database) -> dict[str, str]:
    return {p["key"]: p["name"] for p in list_profiles(db)}


def min_savings(profile: dict, library: dict) -> float:
    own = profile.get("min_savings_pct")
    return library.get("min_savings_pct", 20) if own is None else own


def choose_encoder(profile: dict, hardware: str, verified_hw: list[str], available: list[str]) -> tuple[str, str]:
    """Pick an encoder and return (encoder, worker_type).

    ``auto`` only chooses a GPU encoder that has passed a real test encode on
    this machine; otherwise it falls back to the CPU encoder. A choice made for
    the job or library goes before the profile's own.
    """
    own = profile.get("encoder", "auto")
    if hardware == "auto" and own != "auto":
        if own in verified_hw and (not profile.get("requires_10bit") or "10bit" in own):
            return own, "gpu"
        hardware = "cpu"
    codec = profile.get("codec", "hevc")
    cpu = profile.get("cpu_encoder", "x265_10bit")
    if profile.get("requires_10bit") and "10bit" not in cpu:
        cpu = CPU_ENCODERS.get((codec, 10), "x265_10bit")
    if hardware in ("auto", "gpu"):
        for enc in gpu_encoders(codec, profile.get("bit_depth", 10)):  # NVIDIA, Intel, AMD
            if enc in verified_hw:
                return enc, "gpu"
    if hardware.startswith("encoder:"):
        enc = hardware.split(":", 1)[1]
        return enc, ("gpu" if enc in verified_hw else "cpu")
    return cpu, "cpu"
