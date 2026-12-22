"""Output verification (spec §12 steps 5-9): compare the converted file with the
original and run an FFmpeg decode check. Any failed check rejects the job.
Warnings record harmless differences for the reviewer and never reject it."""

from __future__ import annotations

import math
import os
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..langcodes import _lang
from . import dynamic_hdr, find_executable
from .ffprobe import MediaInfo, ProbeError, hdr_static_metadata, probe

_SPECIAL_LANGS = {"und", "mis", "mul", "zxx"}


@dataclass
class VerifyResult:
    ok: bool
    checks: list[tuple[str, bool, str]] = field(default_factory=list)
    output_info: MediaInfo | None = None
    warnings: list[str] = field(default_factory=list)

    def add(self, name: str, ok: bool, detail: str = "") -> None:
        self.checks.append((name, ok, detail))
        if not ok:
            self.ok = False

    def summary(self) -> str:
        parts = [f"{'PASS' if ok else 'FAIL'} {n}{': ' + d if d else ''}" for n, ok, d in self.checks]
        return "; ".join(parts + [f"WARN {w}" for w in self.warnings])


def _comparable(code: str) -> bool:
    """False for missing, special, private-use or non-ISO 639-2 tags, which HandBrake may rewrite."""
    return len(code) == 3 and code.isalpha() and code not in _SPECIAL_LANGS and not "qaa" <= code <= "qtz"


def _compare_tracks(res: VerifyResult, kind: str, source: list, out: list) -> None:
    """Compare tracks in order: wrong channels or language fails; names and flags only warn."""
    bad_lang, bad_channels = [], []
    for i, (s, o) in enumerate(zip(source, out, strict=False), 1):
        sl, ol = _lang(s.language), _lang(o.language)
        if sl != ol:
            if _comparable(sl):
                bad_lang.append(f"track {i} {sl} -> {ol}")
            else:
                res.warnings.append(f"{kind} track {i} language tag {sl} -> {ol}")
        if kind == "audio" and s.channels != o.channels:
            bad_channels.append(f"track {i} {s.channels} -> {o.channels}")
        if (s.title or "") != (o.title or ""):
            res.warnings.append(f"{kind} track {i} name changed: {s.title or 'none'} -> {o.title or 'none'}")
        for flag in ("default", "forced"):
            before, after = getattr(s, flag), getattr(o, flag)
            if before != after:
                res.warnings.append(f"{kind} track {i} '{flag}' flag {'lost' if before else 'added'}")
    if source:
        if kind == "audio":
            res.add("audio channels match", not bad_channels, ", ".join(bad_channels))
        res.add(f"{kind} languages match", not bad_lang, ", ".join(bad_lang))


def _check_resolution(res: VerifyResult, source: MediaInfo, out: MediaInfo) -> None:
    sw, sh, ow, oh = source.width, source.height, out.width, out.height
    detail = f"{sw}x{sh} -> {ow}x{oh}"
    rw, rh = ow / sw, oh / sh
    # Cropping black bars shortens one side; shrinking both by the same ratio means it was scaled.
    scaled = max(rw, rh) < 0.98 and abs(rw - rh) < 0.005
    ok = 0.55 <= min(rw, rh) and 0.90 <= max(rw, rh) <= 1.01 and not scaled
    res.add("resolution kept", ok, detail)
    if ok and (sw, sh) != (ow, oh):
        res.warnings.append(f"picture cropped: {detail}")


def _compare_hdr(res: VerifyResult, source: dict[str, float], out: dict[str, float]) -> None:
    cll = [k for k in ("max_content", "max_average") if source.get(k) != out.get(k)]
    if cll:
        def fmt(d):
            return "/".join(f"{d[k]:g}" if k in d else "none" for k in ("max_content", "max_average"))
        res.warnings.append(f"HDR MaxCLL/MaxFALL changed: {fmt(source)} -> {fmt(out)}")
    mastering = (source.keys() | out.keys()) - {"max_content", "max_average"}
    if any(k not in source or k not in out or not math.isclose(source[k], out[k], rel_tol=0.01, abs_tol=1e-5)
           for k in mastering):
        res.warnings.append("HDR mastering display metadata changed")


DECODE_MODES = ("full", "sample")
HW_VERIFY_MODES = ("auto", "off")
CLEARLY_FASTER = 1.15


def choose_hw_verify(speeds: dict, mode: str = "auto") -> str | None:
    """Return 'cuda' when benchmarked faster and verified to catch corruption."""
    if mode != "auto":
        return None
    s = speeds.get("cuda") or {}
    return "cuda" if s.get("cpu_fps") and s.get("gpu_fps", 0) >= CLEARLY_FASTER * s["cpu_fps"] else None


def decode_check(path: str, ffmpeg: str | None = None, mode: str = "full",
                 duration_s: float | None = None, register: Callable | None = None,
                 timeout: int = 6 * 3600,
                 progress: Callable[[float, int | None, str], None] | None = None,
                 hwaccel: str | None = None, fallback_cpu: bool = True) -> tuple[bool, str]:
    """Decode the file and report any decoder errors.

    ``full`` decodes everything (slow but thorough). ``sample`` decodes three
    30-second windows (start, middle, end) for quick checks. ``register`` is told
    about the running process, so that cancelling or stopping can end it. ``progress``
    gets the part done, the seconds left and a line of text.
    """
    exe = find_executable("ffmpeg", ffmpeg)
    if not exe:
        return False, "ffmpeg not found"
    windows: list[tuple[float | None, float | None]] = [(None, None)]
    if mode == "sample" and duration_s and duration_s > 120:
        windows = [(0, 30), (duration_s / 2, 30), (max(duration_s - 35, 0), 30)]
    total = sum(length for _, length in windows if length) or duration_s
    began, before = time.monotonic(), 0.0

    def show(seconds: float) -> None:
        if progress and total:
            part, spent = min(1.0, seconds / total), time.monotonic() - began
            if hwaccel:
                label = ("Checking the new file with the graphics card" if windows[0][0] is None
                         else "Checking three parts of the new file with the graphics card")
            else:
                label = ("Playing the new file from start to end to find errors" if windows[0][0] is None
                         else "Playing three parts of the new file to find errors")
            progress(part, round(spent * (1 - part) / part) if part > 0.005 and spent > 3 else None, label)
    show(0)
    errors = []
    for start, length in windows:
        cmd = [exe, "-hide_banner", "-nostdin", "-v", "error", "-xerror", "-nostats", "-progress", "pipe:1"]
        if start is not None:
            cmd += ["-ss", f"{start:.2f}"]
        if hwaccel == "cuda":
            cmd += ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]
        cmd += ["-i", path]
        if length is not None:
            cmd += ["-t", str(length)]
        cmd += ["-map", "0:V:0", "-map", "0:a?", "-f", "null", "-"]
        with (tempfile.TemporaryFile() as messages,
              subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=messages) as proc):
            late = threading.Event()
            timer = threading.Timer(timeout, lambda p=proc, late=late: (late.set(), p.kill()))
            timer.start()
            if register:
                register(proc)
            try:
                for line in proc.stdout:
                    key, _, value = line.decode(errors="replace").strip().partition("=")
                    if key == "out_time_us" and value.isdigit():
                        show(before + int(value) / 1e6)
                proc.wait()
            except BaseException:
                proc.kill()
                raise
            finally:
                timer.cancel()
                if register:
                    register(None)
            if late.is_set():
                return False, "decode check timed out"
            messages.seek(0)
            err = messages.read().decode(errors="replace").strip()
        before += length or 0
        if proc.returncode != 0 or err:
            errors.append(err[:500] or f"exit {proc.returncode}")
    if errors and hwaccel and fallback_cpu:
        return decode_check(path, ffmpeg, mode, duration_s, register, timeout, progress,
                            hwaccel=None, fallback_cpu=False)
    return (not errors), "; ".join(errors)


def measure_hw_verify(sample: str, frames: int, ffmpeg: str | None = None,
                      workdir: Path | None = None) -> dict | None:
    """Benchmark CPU vs CUDA decode verification and prove CUDA detects a truncated file."""
    t0 = time.monotonic()
    ok_cpu, _ = decode_check(sample, ffmpeg, mode="full", hwaccel=None, fallback_cpu=False)
    cpu_s = time.monotonic() - t0
    if not ok_cpu:
        return None
    t1 = time.monotonic()
    ok_gpu, _ = decode_check(sample, ffmpeg, mode="full", hwaccel="cuda", fallback_cpu=False)
    gpu_s = time.monotonic() - t1
    if not ok_gpu:
        return None
    corrupt_dir = workdir if workdir is not None else Path(sample).parent
    corrupt = corrupt_dir / "verify-corrupt-test.mkv"
    try:
        raw = Path(sample).read_bytes()
        corrupt.write_bytes(raw[:int(len(raw) * 0.6)])
        ok_bad, _ = decode_check(str(corrupt), ffmpeg, mode="full", hwaccel="cuda", fallback_cpu=False)
        if ok_bad:
            return None
    finally:
        corrupt.unlink(missing_ok=True)
    return {
        "cpu_fps": round(frames / max(cpu_s, 0.05), 1),
        "gpu_fps": round(frames / max(gpu_s, 0.05), 1),
    }


def _plain(hdr: str | None) -> str | None:
    if hdr == "DV+HLG":
        return "HLG"
    return "HDR10" if "HDR10" in (hdr or "") else hdr


def _check_dynamic(res: VerifyResult, dynamic: dynamic_hdr.Plan, path: str, out: MediaInfo,
                   ffprobe_path: str | None) -> None:
    want = dynamic.expected
    if not want:
        res.warnings.append(f"{dynamic.found} is not in the new file: {dynamic.reason}")
        return
    try:
        # At the start and halfway, as each frame has its own.
        got = [dynamic_hdr.read(path, ffprobe_path, at) for at in (0, (out.duration_s or 0) / 2)]
    except dynamic_hdr.DynamicHdrError as e:
        res.add("Dolby Vision and HDR10+ kept", False, str(e))
        return
    samples = ", ".join(str(g) or "none" for g in got)
    if want.dv_profile is not None:
        # AV1 has its own number for the same thing.
        res.add("Dolby Vision kept", all(g.dv_profile in (want.dv_profile, 10) and g.compat == want.compat
                                         for g in got), f"{dynamic.found} -> {samples}")
        if dynamic.found.dv_profile == 7:
            res.warnings.append("Dolby Vision profile 7 became 8.1. Its second layer, which only a few players use, "
                                "is gone")
    if want.plus:
        res.add("HDR10+ kept", all(g.plus for g in got), f"{dynamic.found} -> {samples}")


def verify_output(source: MediaInfo, source_size: int, output_path: str, profile: dict,
                  ffprobe_path: str | None = None,
                  ffmpeg_path: str | None = None, decode_mode: str = "full",
                  source_path: str | None = None, added_subtitles: list[str | None] | None = None,
                  register: Callable | None = None, progress: Callable | None = None,
                  dynamic: dynamic_hdr.Plan | None = None, hwaccel: str | None = None) -> VerifyResult:
    """``added_subtitles``: languages of the tracks we put after the original subtitles.
    ``dynamic``: what should be left of Dolby Vision and HDR10+."""
    res = VerifyResult(ok=True)
    try:
        out, _ = probe(output_path, ffprobe_path)
    except ProbeError as e:
        res.add("output readable", False, str(e))
        return res
    res.output_info = out
    res.add("output readable", True)

    if source.duration_s and out.duration_s:
        diff = abs(source.duration_s - out.duration_s)
        tol = max(1.5, source.duration_s * 0.005)
        res.add("duration matches", diff <= tol, f"source {source.duration_s:.1f}s, output {out.duration_s:.1f}s")
    else:
        res.add("duration matches", False, "duration unavailable")

    res.add("video stream present", out.video_stream_count >= 1)
    res.add("audio tracks kept", len(out.audio) >= len(source.audio),
            f"{len(source.audio)} -> {len(out.audio)}")
    _compare_tracks(res, "audio", source.audio, out.audio)
    if profile.get("keep_subtitles", True):
        added = added_subtitles or []
        have, want = len(out.subtitles), len(source.subtitles) + len(added)
        res.add("subtitle tracks kept", have == want if added else have >= want,
                f"{len(source.subtitles)} -> {have}" + (f" ({len(added)} added)" if added else ""))
        _compare_tracks(res, "subtitle", source.subtitles, out.subtitles[:max(0, have - len(added))])
        if added and have == want:
            got = [_lang(s.language) for s in out.subtitles[have - len(added):]]
            res.add("added subtitle languages match", got == [_lang(a) for a in added], ", ".join(got))
    if profile.get("keep_chapters", True) and source.chapter_count > 1:
        res.add("chapters kept", out.chapter_count >= source.chapter_count,
                f"{source.chapter_count} -> {out.chapter_count}")
    if source.hdr or profile.get("requires_10bit"):
        res.add("10-bit picture", (out.bit_depth or 0) >= 10, f"output bit depth: {out.bit_depth}")
    if source.hdr and source.hdr != "DV":
        if source.color_primaries and source.color_primaries.lower() != "unknown":
            res.add("HDR primaries kept", source.color_primaries == out.color_primaries,
                    f"{source.color_primaries} -> {out.color_primaries}")
        if source.color_transfer:
            res.add("HDR transfer kept", source.color_transfer == out.color_transfer,
                    f"{source.color_transfer} -> {out.color_transfer}")
        res.add("HDR preserved", _plain(out.hdr) == _plain(source.hdr), f"{source.hdr} -> {out.hdr}")
        if source_path and out.hdr:
            _compare_hdr(res, hdr_static_metadata(source_path, ffprobe_path),
                         hdr_static_metadata(output_path, ffprobe_path))
    if dynamic and dynamic.found:
        _check_dynamic(res, dynamic, output_path, out, ffprobe_path)
    limited = profile.get("max_height") or profile.get("max_width")
    if not limited and source.width and source.height and out.width and out.height:
        _check_resolution(res, source, out)

    # File size is a review decision. Only an empty or invalid result fails verification.
    res.add("nonempty media", source_size > 0 and os.path.getsize(output_path) > 0)

    ok, detail = decode_check(output_path, ffmpeg_path, decode_mode, out.duration_s, register,
                              progress=progress, hwaccel=hwaccel)
    res.add("decodes without errors", ok, detail)
    return res
