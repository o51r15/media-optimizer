"""ffsubsync adapter: line subtitles up with the speech in a video's audio.

ffsubsync (MIT, https://github.com/smacke/ffsubsync) runs as a child process, so a
crash there cannot take the app down. Its default detector prefers subtitles
embedded in the video over the audio, which would compare a bad track with itself,
so we always give it an audio-only WAV.

Its score has no fixed scale and cannot say "wrong subtitle". We therefore sync the
whole file, then ask for the remaining offset of its start, middle and end
separately. The right subtitle agrees with the audio in all three; a subtitle for
another film or cut does not.
"""

from __future__ import annotations

import codecs
import importlib.metadata
import os
import re
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import chardet
import pysubs2

VADS = ("webrtc", "auditok")  # speech detectors; auditok only looks at loudness
DEFAULT_VAD = "webrtc"
MAX_OFFSET_S = 120.0
MAX_SCALE_DEVIATION = 0.05  # 23.976 <-> 25 fps is 0.043
MIN_SHIFT_S = 0.25  # smaller corrections are not noticeable
PART_TOLERANCE_S = 0.5
MIN_CUES = 10

_SCORE = re.compile(r"score: (-?[\d.]+)")
_OFFSET = re.compile(r"offset seconds: (-?[\d.]+)")
_SCALE = re.compile(r"framerate scale factor: (-?[\d.]+)")

Register = Callable[[subprocess.Popen | None], None]


class SyncError(RuntimeError):
    returncode: int | None = None


@dataclass
class SyncResult:
    offset_s: float
    scale: float
    score: float
    cues: int
    max_shift_s: float
    parts: list[float] = field(default_factory=list)
    preview: list[dict] = field(default_factory=list)


def version() -> str | None:
    try:
        return importlib.metadata.version("ffsubsync")
    except importlib.metadata.PackageNotFoundError:
        return None


def _run(cmd: list[str], timeout: int, register: Register | None = None,
         on_line: Callable[[str], None] | None = None) -> str:
    """The output of the program. ``on_line`` gets it line by line while the program runs."""
    machine = Path(cmd[0]).stem.lower() == "ffprobe" or "-J" in cmd
    stderr = subprocess.PIPE if machine and not on_line else subprocess.STDOUT
    errors = None
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": stderr,
                    "env": {**os.environ, "PYTHONUTF8": "1"}}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x00004000 | 0x08000000  # BELOW_NORMAL_PRIORITY | CREATE_NO_WINDOW
    else:
        kwargs["preexec_fn"] = lambda: os.nice(10)
    proc = subprocess.Popen(cmd, **kwargs)
    if register:
        register(proc)
    late = threading.Event()

    def too_late() -> None:
        late.set()
        proc.kill()
    timer = threading.Timer(timeout, too_late)
    timer.daemon = True
    timer.start()
    try:
        if on_line:
            rest = []
            for line in proc.stdout:
                text = line.decode("utf-8", errors="replace").strip()
                if text.startswith("#GUI#progress ") or re.match(r"\w+=", text):
                    on_line(text)
                else:
                    rest.append(line)
            raw = b"".join(rest)
            proc.wait()
        else:
            raw, errors = proc.communicate()
        if late.is_set():
            raise SyncError(f"{Path(cmd[0]).stem} timed out after {timeout}s")
    finally:
        timer.cancel()
        if proc.poll() is None:  # on_line failed
            proc.kill()
            proc.wait()
        if register:
            register(None)
    text = raw.decode("utf-8", errors="replace")
    if proc.returncode != 0:
        detail = errors.decode("utf-8", errors="replace") if errors else text
        error = SyncError(detail.strip()[-500:] or f"{Path(cmd[0]).stem} exited with code {proc.returncode}")
        error.returncode = proc.returncode
        raise error
    return text


def extract(ffmpeg: str, video: str, audio: dict[int, Path], subs: dict[int, Path],
            register: Register | None = None, timeout: int = 4 * 3600,
            progress: Callable[[float], None] | None = None, check: Callable[[], None] | None = None) -> None:
    """Read the video once, writing the given audio tracks as 16 kHz WAV and text subtitles as SRT.

    ``progress`` is told how many seconds of the video were read."""
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-y"]
    if progress:
        cmd += ["-nostats", "-progress", "pipe:1"]
    cmd += ["-i", video]
    for index, path in audio.items():
        # first_pts=0 keeps a late-starting audio track at its real position.
        cmd += ["-map", f"0:a:{index}", "-ac", "1", "-af", "aresample=async=1:first_pts=0", "-ar", "16000",
                "-c:a", "pcm_s16le", str(path)]
    for index, path in subs.items():
        cmd += ["-map", f"0:s:{index}", "-c:s", "srt", str(path)]

    def read(line: str) -> None:
        key, _, value = line.partition("=")
        if key == "out_time_us" and value.isdigit():
            progress(int(value) / 1e6)
    if check:
        check()
    try:
        _run(cmd, timeout, register, read if progress else None)
    except SyncError as e:
        if check:
            check()  # Windows termination and a decode failure can both return 1
        if not subs or not (audio or len(subs) > 1) or e.returncode is None or e.returncode < 0:
            raise
        # A malformed text track must not suppress other usable tracks.
        if audio:
            extract(ffmpeg, video, audio, {}, register, timeout, progress, check)
        succeeded = bool(audio)
        for index, dest in subs.items():
            try:
                extract(ffmpeg, video, {}, {index: dest}, register, timeout, check=check)
                succeeded = True
            except SyncError:
                if check:
                    check()
                dest.unlink(missing_ok=True)
        if not succeeded:
            raise


def decode_text(raw: bytes) -> str:
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError as e:
            raise SyncError("invalid UTF-16 subtitle") from e
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        guess = chardet.detect(raw)
        encoding = guess.get("encoding") if guess.get("confidence", 0) >= 0.5 else None
        try:
            return raw.decode(encoding or "cp1252")
        except UnicodeDecodeError:
            # Legacy Windows text occasionally contains undefined control bytes.
            return raw.decode("cp1252", errors="replace")
        except (UnicodeError, LookupError) as e:
            raise SyncError("unknown subtitle text encoding") from e


def load_subs(path: str | Path) -> pysubs2.SSAFile:
    raw = Path(path).read_bytes()
    text = decode_text(raw)
    try:
        return pysubs2.SSAFile.from_string(text)
    except Exception as e:
        raise SyncError(f"unreadable subtitle file: {e}") from e


def write_srt(source: Path, target: Path) -> None:
    """Write any supported text subtitle as UTF-8 SRT."""
    raw = source.read_bytes()
    if source.suffix.lower() == ".srt":
        try:
            target.write_text(raw.decode("utf-8-sig"), encoding="utf-8", newline="")
            return
        except UnicodeDecodeError:
            pass
    target.write_text(load_subs(source).to_string("srt"), encoding="utf-8")


def _ffsubsync(args: list[str], register: Register | None) -> tuple[list[float], list[float], list[float]]:
    start = ["--ffsubsync"] if getattr(sys, "frozen", False) else [
        "-W", "ignore::RuntimeWarning", "-m", "ffsubsync.ffsubsync"]
    out = _run([sys.executable, *start, *args], 3600, register)
    offsets, scales, scores = ([float(x) for x in rx.findall(out)] for rx in (_OFFSET, _SCALE, _SCORE))
    return offsets, scales, scores


def sync(audio: Path, source: Path, output: Path, ffmpeg: str, vad: str = DEFAULT_VAD,
         register: Register | None = None) -> SyncResult:
    """Sync ``source`` to ``audio`` and write ``output`` in the same format.

    Detected speech is cached next to ``audio``, so further subtitles for the same
    track skip the slow part.
    """
    if vad not in VADS:
        raise SyncError(f"unknown speech detector {vad!r}; use one of {', '.join(VADS)}")
    work = output.parent
    before = load_subs(source)
    feed, synced = source, output
    if source.suffix.lower() == ".vtt":  # ffsubsync cannot read WebVTT
        feed, synced = work / f"{output.stem}-in.srt", work / f"{output.stem}-out.srt"
        feed.write_text(before.to_string("srt"), encoding="utf-8")

    cache = audio.with_suffix(".npz")
    if cache.exists():
        reference = [str(cache)]
    else:
        reference = [str(audio), "--vad", vad, "--serialize-speech", "--ffmpeg-path", str(Path(ffmpeg).parent)]
    try:
        offsets, scales, scores = _ffsubsync(
            [*reference, "-i", str(feed), "-o", str(synced), "--max-offset-seconds", str(int(MAX_OFFSET_S)),
             "--skip-infer-framerate-ratio"], register)
        if not (offsets and scales and scores) or not synced.exists():
            raise SyncError("no speech found in the audio, or the subtitle could not be aligned")
        after = load_subs(synced)
        if synced != output:
            output.write_text(after.to_string("vtt"), encoding="utf-8")
    finally:
        if synced != output:
            feed.unlink(missing_ok=True)
            synced.unlink(missing_ok=True)
    old = sorted((e.start, e.end, e.plaintext) for e in before if not e.is_comment)
    new = sorted((e.start, e.end, e.plaintext) for e in after if not e.is_comment)
    offset, scale = offsets[0], scales[0]
    if len(old) == len(new) and old:
        shift = max(abs(n[0] - o[0]) for o, n in zip(old, new, strict=True)) / 1000
        preview = [{"text": n[2][:200], "old_s": o[0] / 1000, "new_s": n[0] / 1000}
                   for o, n in zip(old[:5], new[:5], strict=True)]
    else:
        end = max((n[1] for n in new), default=0) / 1000
        shift, preview = max(abs(offset), abs(offset + (scale - 1) * end)), []
    parts = _part_offsets(cache, after, work, output.stem, register) if len(new) >= MIN_CUES else []
    return SyncResult(offset, scale, scores[0], len(new), shift, parts, preview)


def _part_offsets(speech: Path, synced: pysubs2.SSAFile, work: Path, stem: str,
                  register: Register | None) -> list[float]:
    events = sorted((e for e in synced if not e.is_comment), key=lambda e: e.start)
    files = []
    for i in range(3):
        part = pysubs2.SSAFile()
        part.events = events[i * len(events) // 3:(i + 1) * len(events) // 3]
        f = work / f"{stem}-part{i}.srt"
        f.write_text(part.to_string("srt"), encoding="utf-8")
        files.append(f)
    try:
        offsets, _, _ = _ffsubsync([str(speech), "-i", *map(str, files), "--overwrite-input", "--max-offset-seconds",
                                    "60", "--no-fix-framerate", "--skip-infer-framerate-ratio"], register)
    finally:
        for f in files:
            f.unlink(missing_ok=True)
    return offsets


def judge(r: SyncResult) -> tuple[str, str]:
    """Return (``in_sync`` | ``shift`` | ``needs_review``, explanation)."""
    if r.cues < MIN_CUES:
        return "needs_review", f"only {r.cues} lines: too few to check against the audio"
    if abs(r.offset_s) > MAX_OFFSET_S or abs(r.scale - 1) > MAX_SCALE_DEVIATION:
        return "needs_review", f"implausible correction ({describe(r)}): probably the wrong subtitle"
    if len(r.parts) != 3 or any(abs(p) > PART_TOLERANCE_S for p in r.parts):
        found = " / ".join(f"{p:+.1f}s" for p in r.parts) or "none"
        return "needs_review", ("start, middle and end do not line up with the audio together "
                                f"({found}): probably the wrong subtitle or a different cut")
    if r.max_shift_s < MIN_SHIFT_S:
        return "in_sync", "already in sync"
    return "shift", describe(r)


def describe(r: SyncResult) -> str:
    text = f"moved {abs(r.offset_s):.2f}s {'later' if r.offset_s >= 0 else 'earlier'}"
    return text if abs(r.scale - 1) < 0.0005 else f"{text}, timing stretched x{r.scale:.3f}"
