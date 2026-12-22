"""HandBrakeCLI adapter: discovery, encoder capability probing, command building, progress parsing.

HandBrakeCLI is run as an independent executable via its documented CLI
(https://handbrake.fr/docs/en/latest/cli/command-line-reference.html).
"""

from __future__ import annotations

import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import tracks
from . import find_executable
from .ffprobe import MediaInfo

# Encoders HandBrake exposes, grouped by hardware family.
HW_FAMILIES = {
    "nvenc": "nvidia",
    "qsv": "intel",
    "vce": "amd",
    "vcn": "amd",
    "mf": "windows-mf",
    "vt": "apple",
}

_PROGRESS = re.compile(
    r"Encoding: task (\d+) of (\d+), ([\d.]+) %"
    r"(?: \(([\d.]+) fps, avg ([\d.]+) fps, ETA (\d+)h(\d+)m(\d+)s\))?"
)


def is_hardware(encoder: str) -> bool:
    """True for GPU/hardware encoders (nvenc_h265, qsv_av1, vt_h265...); svt_av1 is software."""
    return any(tok in HW_FAMILIES for tok in encoder.lower().split("_"))


@dataclass
class HandBrakeInfo:
    path: str
    version: str | None
    encoders: list[str] = field(default_factory=list)

    @property
    def hardware_encoders(self) -> list[str]:
        return [e for e in self.encoders if is_hardware(e)]


@dataclass
class Progress:
    percent: float
    fps: float | None = None
    avg_fps: float | None = None
    eta_s: int | None = None
    task: int = 1
    tasks: int = 1


def parse_progress(line: str) -> Progress | None:
    m = _PROGRESS.search(line)
    if not m:
        return None
    task, tasks, pct = int(m.group(1)), int(m.group(2)), float(m.group(3))
    p = Progress(percent=pct, task=task, tasks=tasks)
    if m.group(4):
        p.fps = float(m.group(4))
        p.avg_fps = float(m.group(5))
        p.eta_s = int(m.group(6)) * 3600 + int(m.group(7)) * 60 + int(m.group(8))
    return p


def parse_encoders(help_text: str) -> list[str]:
    """Extract the list under ``-e, --encoder`` from ``HandBrakeCLI --help``."""
    lines = help_text.splitlines()
    out: list[str] = []
    capture = False
    for line in lines:
        if re.search(r"-e, --encoder\b", line):
            capture = True
            continue
        if capture:
            s = line.strip()
            if not s or s.startswith("-"):
                break
            if " " in s:  # description text, not an encoder name
                break
            out.append(s)
    return out


def detect(override: str | None = None, data_dir: Path | None = None) -> HandBrakeInfo | None:
    exe = find_executable("HandBrakeCLI", override, data_dir)
    if not exe:
        return None
    ver = None
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, timeout=30)
        m = re.search(r"HandBrake\s+(\S+)", out.stdout.decode(errors="replace") + out.stderr.decode(errors="replace"))
        ver = m.group(1) if m else None
        helptext = subprocess.run([exe, "--help"], capture_output=True, timeout=30).stdout.decode(errors="replace")
        encoders = parse_encoders(helptext)
    except (OSError, subprocess.TimeoutExpired):
        return HandBrakeInfo(path=exe, version=ver)
    return HandBrakeInfo(path=exe, version=ver, encoders=encoders)


def test_encoder(exe: str, encoder: str, sample: str, workdir: Path, timeout: int = 120) -> bool:
    """Prove an encoder actually works on this machine by encoding 2s of a sample.

    Listing an encoder in --help does not mean the driver/GPU is usable.
    """
    out = workdir / f"enc-test-{encoder}.mkv"
    try:
        r = subprocess.run(
            [exe, "-i", sample, "-o", str(out), "-e", encoder, "-q", "30",
             "--start-at", "seconds:0", "--stop-at", "seconds:2", "-a", "none", "-s", "none"],
            capture_output=True, timeout=timeout,
        )
        return r.returncode == 0 and out.exists() and out.stat().st_size > 0
    except (OSError, subprocess.TimeoutExpired):
        return False
    finally:
        out.unlink(missing_ok=True)


# "Automatic" uses the graphics card for reading only when it was at least this much faster here.
CLEARLY_FASTER = 1.15
SPLIT_BENCHMARK = ("nvenc_h265_10bit", "nvenc_av1_10bit")
CPU_BENCHMARK = ("x265_10bit", "svt_av1_10bit", "x264")
SPLIT_MODES = ("auto", "off")
SPLIT_CLEARLY_FASTER = 1.10
SPLIT_MAX_SIZE_RATIO = 1.10
SPLIT_TEST_SECONDS = 10
_SPEED = re.compile(r"average encoding speed for job is ([\d.]+) fps")


def decoder_for(encoder: str, verified_hw: list[str]) -> str | None:
    """HandBrake's name for the graphics decoder that goes with this encoder, or with any working card."""
    for name in [encoder] if is_hardware(encoder) else verified_hw:
        if "nvenc" in name:
            return "nvdec"
        if "qsv" in name:
            return "qsv"
    return None


def choose_decoder(profile: dict, encoder: str, verified_hw: list[str], speeds: dict,
                   hdr: str | None = None) -> str | None:
    """The graphics decoder to use, or None for the processor.

    ``speeds`` holds what the hardware test measured: {"nvdec": {"cpu_fps": …, "gpu_fps": …}}.
    """
    want = profile.get("decoding", "auto")
    name = decoder_for(encoder, verified_hw)
    if want == "cpu" or not name:
        return None
    if want == "gpu":
        return name
    # NVDEC gave the same picture for Dolby Vision 8.1 with HDR10+. What other decoders make of it is not known, and
    # the processor encoders need the data that only HandBrake's own decoder passes on.
    if not is_hardware(encoder) or (hdr not in (None, "HDR10", "HLG") and name != "nvdec"):
        return None
    s = speeds.get(name) or {}
    return name if s.get("cpu_fps") and s.get("gpu_fps", 0) >= CLEARLY_FASTER * s["cpu_fps"] else None


def measure_decoding(exe: str, encoder: str, decoder: str, sample: str, frames: int, workdir: Path) -> dict | None:
    """Convert a clip with each way of reading it, and return both speeds."""
    out = workdir / "decode-test.mkv"
    speeds = {}
    try:
        for key, args in (("cpu_fps", []), ("gpu_fps", ["--enable-hw-decoding", decoder])):
            started = time.monotonic()
            r = subprocess.run([exe, "-i", sample, "-o", str(out), "-e", encoder, "-q", "26", "-a", "none",
                                "-s", "none", *args], capture_output=True, timeout=180)
            m = _SPEED.search(r.stderr.decode(errors="replace"))
            if r.returncode or not m:
                return None
            # HandBrake reports 0 for jobs of a few seconds. The whole run, start-up included, gives a safe low figure.
            speeds[key] = round(float(m.group(1)) or frames / max(time.monotonic() - started, 0.1), 1)
        return speeds
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        out.unlink(missing_ok=True)


def audio_kbps(profile: dict, channels: int | None) -> int:
    """Bitrate for converted sound. The chosen value is for surround; mono and stereo need less."""
    return min(profile["audio_bitrate"], 256) if channels in (1, 2) else profile["audio_bitrate"]


def _track_arguments(profile: dict, info: MediaInfo) -> list[str]:
    args = []
    audio = tracks.choose_audio(profile, info.audio)
    if audio:
        def each(values):
            return ",".join(str(v) for v in values)
        channels = [info.audio[c.index].channels for c in audio]
        args += ["--audio", each(c.index + 1 for c in audio),
                 "--aencoder", each(profile["audio_encoder"] if c.convert else "copy" for c in audio),
                 "--ab", each(audio_kbps(profile, n) for n in channels),
                 "--mixdown", each(tracks.mixdown(n)[0] for n in channels)]
    else:
        args += ["--audio", "none"]
    return args


def _subtitle_arguments(profile: dict, info: MediaInfo) -> list[str]:
    subs = tracks.choose_subtitles(profile, info.subtitles)
    return ["--subtitle", ",".join(str(i + 1) for i in subs) if subs else "none"]


def size_limit(profile: dict) -> tuple[int | None, int | None]:
    """Largest width and height. "1080p" also means at most 1920 wide, as wide films are lower than 1080."""
    h = profile.get("max_height")
    return profile.get("max_width") or (h and -(-h * 16 // 9 // 2) * 2), h


def choose_split_encode(encoder: str, info: MediaInfo | None, profile: dict, measured: dict,
                        mode: str = "auto", gpu_workers: int = 1) -> bool:
    """Use NVIDIA split-frame encoding when benchmarked faster on 4K with a single GPU worker."""
    if mode != "auto" or gpu_workers > 1 or encoder not in SPLIT_BENCHMARK or not info:
        return False
    if not ((info.width or 0) >= 3840 or (info.height or 0) >= 2160):
        return False
    max_w, max_h = size_limit(profile)
    if (max_w and max_w < 3840) or (max_h and max_h < 2160):
        return False
    s = measured.get(encoder) or {}
    return bool(s.get("base_fps") and s.get("split_fps", 0) >= SPLIT_CLEARLY_FASTER * s["base_fps"]
                and s.get("size_ratio", 1.0) <= SPLIT_MAX_SIZE_RATIO)


def measure_cpu_encoder(exe: str, encoder: str, sample: str, workdir: Path, timeout: int = 120) -> float | None:
    """Benchmark a CPU encoder on 2 seconds of the sample clip and return average fps."""
    out = workdir / f"cpu-test-{encoder}.mkv"
    try:
        started = time.monotonic()
        r = subprocess.run(
            [exe, "-i", sample, "-o", str(out), "-e", encoder, "-q", "28",
             "--start-at", "seconds:0", "--stop-at", "seconds:2", "-a", "none", "-s", "none"],
            capture_output=True, timeout=timeout,
        )
        if r.returncode or not out.exists() or out.stat().st_size == 0:
            return None
        m = _SPEED.search(r.stderr.decode(errors="replace"))
        fps = float(m.group(1)) if m else 0.0
        # HandBrake reports 0 for very short jobs. Elapsed time gives a safe low figure.
        return round(fps or 48 / max(time.monotonic() - started, 0.1), 1)
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        out.unlink(missing_ok=True)


def measure_split_encode(exe: str, encoder: str, sample: str, frames: int, workdir: Path,
                         decoder: str | None = None) -> dict | None:
    """Benchmark default vs split-frame encoding on a short 4K clip."""
    base_out = workdir / f"split-base-{encoder}.mkv"
    split_out = workdir / f"split-on-{encoder}.mkv"
    common = ["--start-at", "seconds:0", "--stop-at", f"seconds:{SPLIT_TEST_SECONDS}",
              "-e", encoder, "-q", "26", "-a", "none", "-s", "none"]
    if decoder:
        common += ["--enable-hw-decoding", decoder]
    speeds: dict[str, float] = {}
    sizes: dict[str, int] = {}
    try:
        for key, out, extra in (("base_fps", base_out, []),
                                ("split_fps", split_out, ["-x", "split_encode_mode=forced"])):
            started = time.monotonic()
            r = subprocess.run([exe, "-i", sample, "-o", str(out), *common, *extra],
                               capture_output=True, timeout=180)
            m = _SPEED.search(r.stderr.decode(errors="replace"))
            if r.returncode or not out.exists() or out.stat().st_size == 0:
                return None
            fps = float(m.group(1)) if m else 0.0
            # HandBrake reports 0 for very short jobs. Elapsed time gives a safe low figure.
            speeds[key] = round(fps or frames / max(time.monotonic() - started, 0.1), 1)
            sizes[key] = out.stat().st_size
        return {
            "base_fps": speeds["base_fps"],
            "split_fps": speeds["split_fps"],
            "size_ratio": round(sizes["split_fps"] / sizes["base_fps"], 4),
        }
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        base_out.unlink(missing_ok=True)
        split_out.unlink(missing_ok=True)


def build_command(exe: str, source: str, output: str, profile: dict, encoder: str,
                  info: MediaInfo | None = None, decoder: str | None = None, dynamic_hdr: bool = True,
                  split_encode: bool = False) -> list[str]:
    """Translate one of our profiles into HandBrakeCLI arguments.

    Defaults preserve all audio (passthrough where possible), all subtitles and
    chapters, so verification can require that nothing was lost. A profile that
    picks or converts tracks needs ``info`` about the source. ``dynamic_hdr``: whether HandBrake should pass on
    Dolby Vision and HDR10+, which it can do with its processor encoders.
    """
    selective = tracks.is_selective(profile)
    pick_subtitles = selective or profile.get("subtitle_indexes") is not None
    if pick_subtitles and info is None:
        raise ValueError("this profile needs details of the source")
    cmd = [exe, "-i", source, "-o", output, "--format", profile.get("container", "av_mkv")]
    cmd += ["-e", encoder]
    if profile.get("encoder_preset"):
        cmd += ["--encoder-preset", _preset_for(encoder, profile["encoder_preset"])]
    cmd += ["-q", str(_quality_for(encoder, profile))]
    width, height = size_limit(profile)
    if height:
        cmd += ["--maxHeight", str(height)]
    if width:
        cmd += ["--maxWidth", str(width)]
        # Without this HandBrake shrinks one side only, and players stretch the picture back.
        cmd += ["--loose-anamorphic"]
    cmd += ["--crop-mode", profile.get("crop_mode", "conservative")]
    if profile.get("tune") and "x26" in encoder:
        cmd += ["--encoder-tune", profile["tune"]]
    # Frame rate: keep source.
    cmd += ["--vfr"]
    if not dynamic_hdr:
        cmd += ["--no-hdr-dynamic-metadata"]
    if decoder:
        cmd += ["--enable-hw-decoding", decoder]
    if split_encode:
        cmd += ["-x", "split_encode_mode=forced"]
    # Audio: keep every track; passthrough lossless/surround, fall back to the profile codec.
    cmd += _track_arguments(profile, info) if selective else ["--all-audio", "--aencoder", "copy"]
    cmd += _subtitle_arguments(profile, info) if pick_subtitles else ["--all-subtitles"]
    # MKV can carry multichannel PCM or FLAC losslessly. Do not implicitly downmix 7.1 to AC3.
    mkv = profile.get("container", "av_mkv") == "av_mkv"
    fallback = profile.get("audio_fallback", "ac3")
    copied = [info.audio[c.index] for c in tracks.choose_audio(profile, info.audio) if not c.convert] if info else []
    if any((a.channels or 0) > 6 and (a.codec.startswith("pcm_") or a.codec in ("truehd", "dts", "flac", "mlp"))
           for a in copied):
        if mkv:
            fallback = "flac24"
        else:
            raise ValueError("choose MKV or explicitly convert the audio to avoid a 7.1 channel downmix")
    mask = "aac,ac3,eac3,truehd,dts,dtshd,mp3,flac,opus"
    cmd += ["--audio-copy-mask", mask + (",pcm" if mkv else ""), "--audio-fallback", fallback]
    # Pass source track names through. Not --aname/--subname: those split on commas, so a comma in one
    # title shifts every later name. Automatic naming would label an unnamed 5.1 track "Stereo".
    cmd += ["--keep-aname", "--keep-subname", "--automatic-naming-behaviour", "off"]
    if profile.get("keep_chapters", True):
        cmd += ["--markers"]
    return cmd


def _quality_for(encoder: str, profile: dict) -> float:
    # Hardware encoders use a different CQ scale; profiles carry both.
    if is_hardware(encoder) and profile.get("hw_quality") is not None:
        return profile["hw_quality"]
    if "av1" in encoder and profile.get("av1_quality") is not None:
        return profile["av1_quality"]
    return profile.get("quality", 22)


def _preset_for(encoder: str, preset: str) -> str:
    if "svt_av1" in encoder:
        return {"slowest": "2", "slower": "3", "slow": "4", "fast": "8", "faster": "9",
                "veryfast": "10"}.get(preset, "6")
    if "nvenc" in encoder:
        return "fastest" if preset == "veryfast" else preset
    if any(t in encoder for t in ("qsv", "vce", "vcn")):
        return {"slowest": "quality", "slower": "quality", "slow": "quality", "medium": "balanced"}.get(preset, "speed")
    return "veryslow" if preset == "slowest" else preset
