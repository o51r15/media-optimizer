"""Keeping Dolby Vision and HDR10+: the instructions for each scene that some HDR videos carry.

HandBrake's processor encoders pass them on. Encoders of graphics cards leave them out, so for those this module copies
them out of the original while it is converted, and puts them into the new video afterwards. The picture is not touched.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from . import find_executable, handbrake, subsync
from .ffprobe import MediaInfo

TOOLS = ("dovi_tool", "hdr10plus_tool", "mkvmerge", "mkvpropedit")
_HOURS = 4 * 3600
_HIDDEN: dict = {"creationflags": 0x08000000} if sys.platform == "win32" else {}  # CREATE_NO_WINDOW
_QUIET: dict = {"creationflags": 0x08004000} if sys.platform == "win32" \
    else {"preexec_fn": lambda: os.nice(10)}  # also BELOW_NORMAL_PRIORITY


class DynamicHdrError(RuntimeError):
    pass


@dataclass(frozen=True)
class Dynamic:
    """What a video has. ``compat``: what its plain picture is, 1 for HDR10."""
    dv_profile: int | None = None
    compat: int | None = None
    plus: bool = False

    def __bool__(self) -> bool:
        return self.dv_profile is not None or self.plus

    def __str__(self) -> str:
        dv = None
        if self.dv_profile is not None:
            name = f"{self.dv_profile}.{self.compat}" if self.dv_profile in (8, 10) and self.compat else self.dv_profile
            dv = f"Dolby Vision (profile {name})"
        return " and ".join(x for x in (dv, "HDR10+" if self.plus else None) if x)


def read(path: str, ffprobe_path: str | None = None, at: float = 0) -> Dynamic:
    """From the first frames after ``at`` seconds. HDR10+ is not announced anywhere else in a file."""
    exe = find_executable("ffprobe", ffprobe_path)
    if not exe:
        raise DynamicHdrError("ffprobe not found")
    try:
        r = subprocess.run([exe, "-v", "error", "-of", "json", "-select_streams", "V:0",
                            "-read_intervals", f"{at:.0f}%+#5", "-show_streams", "-show_frames", path],
                           capture_output=True, timeout=120, check=False, **_HIDDEN)
        d = json.loads(r.stdout.decode("utf-8", errors="replace") or "{}")
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as e:
        raise DynamicHdrError(f"could not read the HDR information of {path}: {e}") from e
    if not d.get("frames"):
        raise DynamicHdrError(f"could not read the HDR information of {path}")
    record = next((s for v in d.get("streams") or [] for s in v.get("side_data_list") or [] if "dv_profile" in s), None)
    kinds = {s.get("side_data_type", "") for f in d["frames"] for s in f.get("side_data_list") or []}
    if not any(k.startswith("Dolby Vision") for k in kinds):
        record = None  # announced, but the frames have nothing
    return Dynamic(record["dv_profile"] if record else None,
                   record.get("dv_bl_signal_compatibility_id") if record else None,
                   any("2094-40" in k or "HDR10+" in k for k in kinds))


def missing_tools() -> list[str]:
    return [t for t in TOOLS if not find_executable(t)]


def shrinks(profile: dict, width: int | None, height: int | None) -> bool:
    max_w, max_h = handbrake.size_limit(profile)
    return bool((max_w and width and width > max_w) or (max_h and height and height > max_h))


def lost_because(profile: dict, encoder: str, codec: str | None, width: int | None, height: int | None) -> str | None:
    """Why this conversion cannot keep them, or None."""
    if not profile.get("keep_dynamic_hdr", True):
        return "keeping it is switched off in Settings"
    if not handbrake.is_hardware(encoder):
        return None if "10bit" in encoder or "12bit" in encoder else "the result has 8-bit colours"
    if "h265" not in encoder:
        return "the graphics card can only keep it with H.265. Choose H.265, or convert with the processor"
    if codec != "hevc":
        return "the graphics card can only keep it when the original is H.265. Convert with the processor"
    if profile.get("container") == "av_mp4":
        return "with the graphics card it can only be kept in MKV files"
    if shrinks(profile, width, height):
        return "the picture is made smaller. Keep the picture size, or convert with the processor"
    return None


@dataclass
class Plan:
    """``how``: "encoder" (HandBrake does it), "inject" (this module does it) or None, then ``reason`` says why."""
    found: Dynamic
    how: str | None = None
    reason: str | None = None

    @property
    def expected(self) -> Dynamic:
        if not self.how:
            return Dynamic()
        # Profile 7 (discs) has a second layer that no encoder can make. Without it, it is profile 8.1.
        return Dynamic(8, 1, self.found.plus) if self.found.dv_profile == 7 else self.found


def plan(profile: dict, encoder: str, source: MediaInfo, found: Dynamic) -> Plan:
    if found.dv_profile == 5 or (found.dv_profile is not None and source.hdr == "DV"
                                 and source.color_transfer != "arib-std-b67"):
        raise DynamicHdrError("this video has only Dolby Vision colours and no normal HDR picture. "
                              "Converting it would give wrong colours")
    if not found:
        return Plan(found)
    reason = lost_because(profile, encoder, source.video_codec, source.width, source.height)
    if reason:
        return Plan(found, reason=reason)
    if not handbrake.is_hardware(encoder):
        return Plan(found, "encoder")
    if gone := missing_tools():
        raise DynamicHdrError(f"{found} cannot be kept, because {' and '.join(gone)} is missing. See the System Status "
                              "page. Or convert with the processor, or switch this off in Settings")
    return Plan(found, "inject")


class Extraction:
    """Copies the instructions out of ``source`` in the background, in one go for both kinds.

    It runs beside the conversion, which is limited by the encoder, so reading the file twice costs no extra time.
    """
    def __init__(self, source: str, found: Dynamic, folder: Path, ffmpeg_path: str | None = None):
        self.source, self.found, self.folder = source, found, folder
        self.ffmpeg = find_executable("ffmpeg", ffmpeg_path)
        self.rpu = folder / "rpu.bin" if found.dv_profile is not None else None
        self.plus = folder / "hdr10plus.json" if found.plus else None
        self.error: str | None = None
        self._stop = threading.Event()
        self._procs: list[subprocess.Popen] = []
        folder.mkdir(parents=True, exist_ok=True)
        self._thread = threading.Thread(target=self._run, daemon=True, name="dynamic-hdr")
        self._thread.start()

    def _commands(self) -> list[list[str]]:
        out = []
        if self.rpu:
            mode = ["-m", "2"] if self.found.dv_profile == 7 else []
            out.append([find_executable("dovi_tool"), *mode, "extract-rpu", "-", "-o", str(self.rpu)])
        if self.plus:
            out.append([find_executable("hdr10plus_tool"), "extract", "-", "-o", str(self.plus)])
        return out

    def _start(self, cmd: list[str], log, **pipes) -> subprocess.Popen:
        p = subprocess.Popen(cmd, stderr=log, **pipes, **_QUIET)
        self._procs.append(p)
        return p

    def _run(self) -> None:
        logs = []
        try:
            readers = []
            for n, cmd in enumerate(self._commands()):
                logs.append((self.folder / f"tool-{n}.log").open("w+b"))
                readers.append(self._start(cmd, logs[-1], stdin=subprocess.PIPE, stdout=logs[-1]))
            logs.append((self.folder / "ffmpeg.log").open("w+b"))
            src = self._start([self.ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-i", self.source, "-map",
                               "0:V:0", "-c", "copy", "-bsf:v", "hevc_mp4toannexb", "-f", "hevc", "-",
                               "-map", "0:V:0", "-c", "copy", "-f", "framecrc", "-y", str(self.folder / "frames.txt")],
                              logs[-1], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
            broken = False
            while not broken and not self._stop.is_set() and (chunk := src.stdout.read(1 << 20)):
                try:
                    for r in readers:
                        r.stdin.write(chunk)
                except OSError:  # it ended; its log says why
                    broken = True
            if broken or self._stop.is_set():
                src.kill()  # nobody reads its output any more
            for r in readers:
                with contextlib.suppress(OSError):
                    r.stdin.close()
            for p, log in zip([*readers, src], logs, strict=True):
                if p.wait() and not self.error:
                    log.seek(0)
                    self.error = log.read().decode(errors="replace").strip()[-300:] or f"exit {p.returncode}"
        except Exception as e:
            self.error = self.error or str(e) or type(e).__name__
        finally:
            for p in self._procs:
                if p.poll() is None:
                    p.kill()
                p.wait()
            for log in logs:
                log.close()

    def times(self) -> list[float]:
        """When each frame of the original is shown, in milliseconds."""
        unit, out = 1.0, []
        with (self.folder / "frames.txt").open(encoding="utf-8") as f:
            for line in f:
                if line.startswith("#tb"):
                    unit = 1000 * float(Fraction(line.split(":")[1].strip()))
                elif not line.startswith("#"):
                    try:
                        out.append(int(line.split(",")[2]) * unit)
                    except (ValueError, IndexError) as e:
                        raise DynamicHdrError("missing source timestamp, cannot align HDR metadata") from e
        return sorted(out)

    def leave_out(self, frames: list[int], register: Callable | None = None) -> None:
        """Forget the data of these frames, counted from 0 in the order they are shown."""
        job = self.folder / "leave-out.json"
        job.write_text(json.dumps({"remove": [f"{a}-{b}" for a, b in ranges(frames)]}))
        for tool, file in (("dovi_tool", self.rpu), ("hdr10plus_tool", self.plus)):
            if file:
                new = file.with_name(f"new-{file.name}")
                subsync._run([find_executable(tool), "editor", "-i", str(file), "-j", str(job), "-o", str(new)],
                             600, register)
                new.replace(file)

    def stop(self) -> None:
        self._stop.set()
        for p in list(self._procs):
            if p.poll() is None:
                p.kill()
        self._thread.join(timeout=20)

    def wait(self, check: Callable[[], None]) -> None:
        """``check`` raises when the job was cancelled."""
        while self._thread.is_alive():
            check()
            self._thread.join(timeout=0.5)
        if self.error:
            raise DynamicHdrError(f"it could not be read from the original: {self.error}")


def _video_times(video: Path, ffprobe: str, register: Callable | None) -> list[float]:
    """When each frame is shown, in milliseconds."""
    text = subsync._run([ffprobe, "-v", "error", "-select_streams", "V:0", "-show_entries", "packet=pts_time",
                         "-of", "csv=p=0", str(video)], _HOURS, register)
    try:
        times = sorted(1000 * float(x.strip(",")) for x in text.split() if x.strip(","))
    except ValueError as e:
        raise DynamicHdrError("missing output timestamp, cannot align HDR metadata") from e
    if not times or any(not math.isfinite(t) for t in times):
        raise DynamicHdrError("no usable timestamps for HDR metadata")
    return times


def ranges(numbers: list[int]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for n in numbers:
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return [(a, b) for a, b in out]


def skipped(old: list[float], new: list[float]) -> list[int] | None:
    """Which frames of the original are not in the new video, or None if that is not certain.

    HandBrake skips frames that cannot be decoded, such as the first ones of a video that was cut. The others keep
    their times, apart from one shift for all of them.
    """
    if len(set(old)) != len(old) or len(set(new)) != len(new):
        return None  # frame removal is ambiguous
    missing = len(old) - len(new)
    if missing <= 0 or not new or missing > 50:
        return [] if missing == 0 else None
    near = min(b - a for a, b in zip(old, old[1:], strict=False)) / 2
    found = []
    for first in range(missing + 1):
        shift, out, n = new[0] - old[first], [], 0
        for i, t in enumerate(old):
            if n < len(new) and abs(new[n] - shift - t) < near:
                n += 1
            else:
                out.append(i)
        if n == len(new):
            found.append((abs(shift), out))
    # With an even rate and only frames at the start or end missing, several shifts fit. Then only no shift is certain.
    exact = [out for shift, out in found if shift < near]
    return exact[0] if exact else found[0][1] if len(found) == 1 else None


def track_options(p: dict, times: list[float], folder: Path) -> list[str]:
    """What HandBrake wrote about the video track, for mkvmerge, which makes the track anew."""
    out = []
    for key, option in (("language", "--language"), ("track_name", "--track-name"),
                        ("color_matrix_coefficients", "--colour-matrix-coefficients"),
                        ("color_range", "--colour-range"),
                        ("color_transfer_characteristics", "--colour-transfer-characteristics"),
                        ("color_primaries", "--colour-primaries"), ("chroma_siting", "--chroma-siting"),
                        ("max_content_light", "--max-content-light"), ("max_frame_light", "--max-frame-light"),
                        ("chromaticity_coordinates", "--chromaticity-coordinates"),
                        ("white_color_coordinates", "--white-colour-coordinates"),
                        ("max_luminance", "--max-luminance"), ("min_luminance", "--min-luminance"),
                        ("display_dimensions", "--display-dimensions")):
        if p.get(key) not in (None, ""):
            out += [option, f"0:{p[key]}"]
    base = min(0.0, times[0])
    (folder / "times.txt").write_text("# timestamp format v2\n" + "".join(f"{t-base:.6f}\n" for t in times))
    return [*out, "--timestamps", f"0:{folder / 'times.txt'}"]


def inject(video: Path, data: Extraction, ffmpeg_path: str | None, ffprobe_path: str | None,
           register: Callable | None = None, show: Callable[[float], None] = lambda part: None) -> int:
    """Put what ``data`` collected into ``video`` (MKV). On failure it stays as it was. Returns the number of frames."""
    folder, size = data.folder, video.stat().st_size
    mkvmerge, dovi_tool, hdr10plus_tool = (find_executable(x) for x in ("mkvmerge", "dovi_tool", "hdr10plus_tool"))
    failed: list[BaseException] = []

    def run(cmd: list[str], target: Path, start: float, end: float) -> None:
        """The tools do not say how far they are, but the size of the file they write does."""
        done = threading.Event()
        running: list[subprocess.Popen] = []

        def note(p: subprocess.Popen | None) -> None:
            running[:] = [p] if p else []
            if register:
                register(p)

        def watch() -> None:
            while not done.wait(1):
                try:
                    show(start + (end - start) * (min(1.0, target.stat().st_size / size) if target.exists() else 0))
                except Exception as e:  # cancelled
                    failed.append(e)
                    for p in list(running):
                        p.kill()
                    return
        t = threading.Thread(target=watch, daemon=True)
        t.start()
        try:
            subsync._run(cmd, _HOURS, note)
        finally:
            done.set()
            t.join()
        if failed:
            raise failed[0]

    frames = []
    if data.rpu:
        text = subsync._run([dovi_tool, "info", "-i", str(data.rpu), "--summary"], 600, register)
        frames.append(int(text.partition("Frames:")[2].split()[0]))
    if data.plus:
        frames.append(len(json.loads(data.plus.read_text(encoding="utf-8"))["SceneInfo"]))
    times = _video_times(video, find_executable("ffprobe", ffprobe_path), register)
    if any(n != len(times) for n in frames):
        was = data.times()
        gone = skipped(was, times) if all(n == len(was) for n in frames) else None
        if not gone:
            raise DynamicHdrError(f"the new video has {len(times)} frames and the original has {frames[0]}")
        data.leave_out(gone, register)
    show(0.1)
    raw, target = folder / "video.hevc", folder / "new.mkv"
    run([find_executable("ffmpeg", ffmpeg_path), "-hide_banner", "-nostdin", "-v", "error", "-y", "-i", str(video),
         "-map", "0:V:0", "-c", "copy", "-bsf:v", "hevc_mp4toannexb", "-f", "hevc", str(raw)], raw, 0.1, 0.3)
    # Dolby Vision goes last: its data has to be at the end of each frame.
    for cmd, start in (([hdr10plus_tool, "inject", "-j", str(data.plus)] if data.plus else [], 0.3),
                       ([dovi_tool, "inject-rpu", "--rpu-in", str(data.rpu)] if data.rpu else [], 0.5)):
        if cmd:
            new = folder / f"{Path(cmd[0]).stem}.hevc"
            run([*cmd, "-i", str(raw), "-o", str(new)], new, start, start + 0.2)
            raw.unlink()
            raw = new
    known = json.loads(subsync._run([mkvmerge, "-J", str(video)], 600, register))
    track = next(t for t in known["tracks"] if t["type"] == "video")
    try:
        run([mkvmerge, "-q", "-o", str(target), *track_options(track["properties"], times, folder), str(raw),
             "-D", str(video)], target, 0.7, 1)
    except subsync.SyncError as e:  # mkvmerge also ends with an error code when it only has a warning
        if e.returncode != 1 or not target.is_file() or not target.stat().st_size:
            raise
    if rate := track["properties"].get("default_duration"):
        # Without its frame rate players guess one. mkvmerge leaves it out when it is given the time of each frame.
        subsync._run([find_executable("mkvpropedit"), str(target),
                      "--edit", "track:v1", "--set", f"default-duration={rate}"], 600, register)
    _replace(target, video)
    return len(times)


def _replace(source: Path, target: Path, seconds: float = 10) -> None:
    """Another program, such as a virus scanner, may hold the file for a moment."""
    end = time.monotonic() + seconds
    while True:
        try:
            return os.replace(source, target)
        except PermissionError:
            if time.monotonic() > end:
                raise
            time.sleep(0.25)
