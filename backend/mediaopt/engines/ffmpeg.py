"""Small FFmpeg jobs."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from . import find_executable


def make_test_clip(out: Path, ffmpeg: str | None = None) -> None:
    """A three-second 720p test pattern, used to try graphics encoders without reading any media."""
    _make(out, ["-i", "testsrc2=size=1280x720:rate=24:duration=3", "-c:v", "mpeg4", "-q:v", "4"], ffmpeg, 60)


CLIP_4K_FRAMES = 40 * 24


def make_4k_clip(out: Path, decoder: str, ffmpeg: str | None = None) -> None:
    """Forty seconds like a 4K disc: 10-bit H.265 at 60 Mbit/s. Made on the same graphics card."""
    codec = {"nvdec": "hevc_nvenc", "qsv": "hevc_qsv"}[decoder]
    # FFmpeg builds differ in the 10-bit input format supported by the hardware encoder.
    for fmt in ("p010le", "yuv420p10le"):
        try:
            _make(out, ["-i", "testsrc2=size=3840x2160:rate=24:duration=40", "-vf",
                        f"noise=alls=14:allf=t,format={fmt}", "-c:v", codec, "-profile:v", "main10",
                        "-b:v", "60M", "-maxrate", "80M", "-bufsize", "80M"], ffmpeg, 180)
            return
        except RuntimeError:
            if fmt == "yuv420p10le":
                raise


def _make(out: Path, args: list[str], ffmpeg: str | None, timeout: int) -> None:
    exe = find_executable("ffmpeg", ffmpeg)
    if not exe:
        raise RuntimeError("FFmpeg was not found")
    r = subprocess.run(
        [exe, "-hide_banner", "-nostdin", "-v", "error", "-y", "-f", "lavfi", *args, str(out)],
        capture_output=True, timeout=timeout, creationflags=0x08000000 if sys.platform == "win32" else 0)
    if r.returncode:
        raise RuntimeError(r.stderr.decode(errors="replace").strip()[:300] or f"FFmpeg exited with {r.returncode}")
