"""Add synced copies of badly timed subtitles, and downloaded missing ones, to a converted file.

Runs inside a conversion job. Every original track is kept as it is; a copy that
passed the sync checks is added after them, switched off by default. Problems here
never fail the conversion: the file is simply left without the extra track.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from . import converted, paths, replace, subfetch, tracks
from . import tracks as tracks_of  # where a local name hides it
from .engines import find_executable, subsync
from .engines.ffprobe import MediaInfo, probe
from .engines.verify import _lang
from .subtitles import READING, TEXT_CODECS, SubtitleError, choose_audio, match_sidecars

SUFFIX = "(synced)"
UNNAMED = "Synced"
Progress = Callable[[float, int | None, str], None]
DOWNLOADED = ", synced)"  # "English (OpenSubtitles, synced)"


class Skipped(Exception):
    """The user does not want to wait for the rest of the check."""


@dataclass
class Outcome:
    label: str
    language: str | None
    title: str | None
    note: str = ""
    file: Path | None = None  # SRT to add to the output
    # downloaded | included | fixed | in_sync | unsure | not_found | not_set_up | skipped | failed
    result: str = "failed"
    off: str = ""  # how far the timing was off, in plain words
    online: bool = False
    source: str = "OpenSubtitles"  # where it was looked for or found
    forced: bool = False

    def text(self) -> str:
        return f"{self.label}: {self.note}"


@dataclass
class _Source:
    outcome: Outcome
    stream_index: int | None = None  # embedded track
    path: str | None = None  # sidecar file
    download: bool = False  # look for it online
    wanted: bool = False  # the user asked to have this file inside the video


def _synced_title(title: str | None) -> str:
    return f"{title} {SUFFIX}" if title else UNNAMED


def _is_copy(title: str | None) -> bool:
    return title == UNNAMED or (title or "").endswith((SUFFIX, DOWNLOADED))


def _siblings(folder: str) -> list[str]:
    try:
        return os.listdir(folder)
    except OSError:
        return []


def _missing(video: str, info: MediaInfo, lib: dict) -> list[str]:
    present = [(None if _lang(s.language) == "und" else _lang(s.language),
                s.forced or bool(re.search(r"\bforced\b", s.title or "", re.I)))
               for s in info.subtitles if s.codec in TEXT_CODECS]
    present += [(lang, forced) for _, lang, forced in match_sidecars(video, _siblings(os.path.dirname(video)))]
    return subfetch.missing_languages(lib, present)


def find_sources(video: str, info: MediaInfo, wanted: frozenset[str] = frozenset(),
                 languages: list[str] | None = None, kept: list[int] | None = None) -> list[_Source]:
    """The text subtitles of the video that have no synced copy yet. ``wanted``: files to add in any case.

    ``languages``: only these, and subtitles without a language tag. ``kept``: only these tracks of the video."""
    def skip(language: str | None) -> bool:
        return languages is not None and not tracks_of.in_languages(language, languages)
    out = []
    tracks = [(i, s, _lang(s.language)) for i, s in enumerate(info.subtitles)]
    existing = {(lang, s.title) for _, s, lang in tracks}
    for i, s, lang in tracks:
        title = _synced_title(s.title)
        if s.codec not in TEXT_CODECS or _is_copy(s.title) or (lang, title) in existing:
            continue
        if skip(s.language) or kept is not None and i not in kept:
            continue
        label = f"track {i + 1} ({', '.join(x for x in (lang, s.title) if x)})"
        out.append(_Source(Outcome(label, None if lang == "und" else lang, title, forced=tracks_of.is_forced(s)),
                           stream_index=i))
    folder = os.path.dirname(video)
    for name, language, forced in match_sidecars(video, _siblings(folder)):
        path = os.path.join(folder, name)
        if os.path.normcase(path) in wanted and paths.is_within(path, folder):
            title = _synced_title(f"{subfetch.name_of(language)}{' forced' if forced else ''}" if language else None)
            if (_lang(language), title) not in existing:
                out.append(_Source(Outcome(name, language, title, forced=forced), path=path, wanted=True))
            continue
        if paths.is_within(path, folder) and not skip(language) and (_lang(language), UNNAMED) not in existing:
            out.append(_Source(Outcome(name, language, _synced_title(None), forced=forced), path=path))
    return out


def prepare(pool, media: dict, lib: dict, info: MediaInfo, tmp: Path, register,
            check: Callable[[], None] = lambda: None, languages: list[str] | None = None,
            kept: list[int] | None = None, progress: Progress = lambda part, left, text: None) -> list[Outcome]:
    """Sync the text subtitles of the source and look for missing ones. Outcomes with a ``file`` are to be added.

    ``languages`` and ``kept`` limit what is compared, see ``find_sources``. ``check`` may raise Skipped, which keeps
    what was finished. ``progress`` is told the part that is done (0 to 1), the seconds left and the current step."""
    wanted = wanted_files(pool.db, media["id"])
    sources = []
    if lib["add_synced_subtitles"] or wanted:
        sources = find_sources(media["path"], info, wanted, languages, kept)
    if not lib["add_synced_subtitles"]:
        sources = [s for s in sources if s.wanted]
    sites = pool.subtitle_sources(automatic=True)
    where = " or ".join(s.name for s in sites) or "OpenSubtitles"
    for lang in _missing(media["path"], info, lib):
        name = subfetch.name_of(lang)
        o = Outcome(f"{name} from {where}", lang, name, online=True, source=where)
        sources.append(_Source(o, download=True))
    outcomes = [s.outcome for s in sources]
    if not sites:
        for s in (s for s in sources if s.download):
            s.outcome.result = "not_set_up"
            s.outcome.note = "not searched: no subtitle site is set up and switched on (see Settings)"
        sources = [s for s in sources if not s.download]
    if not sources:
        return outcomes
    try:
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        _prepare(pool, media, lib, info, sources, tmp, register, check, progress)
    except Exception as e:
        for o in (o for o in outcomes if not o.note):
            if _was_skipped(e, check):
                o.result, o.note = "skipped", "not checked: you skipped it"
            else:
                o.note = f"not checked: {str(e)[:300]}"
    return outcomes


def _was_skipped(e: Exception, check: Callable[[], None]) -> bool:
    """Skipping ends the running program, which looks like a failure of that program."""
    try:
        check()
    except Exception as why:
        return isinstance(why, Skipped)
    return isinstance(e, Skipped)


def wanted_files(db, media_id: int) -> frozenset[str]:
    """Subtitle files next to the video that the user wants inside the converted file."""
    return frozenset(os.path.normcase(r["path"]) for r in db.query(
        "SELECT path FROM subtitles WHERE media_id=? AND kind='sidecar' AND embed=1 AND size_bytes IS NOT NULL",
        (media_id,)))


def _prepare(pool, media: dict, lib: dict, info: MediaInfo, sources: list[_Source], tmp: Path, register,
             check: Callable[[], None], progress: Progress) -> None:
    ffmpeg = find_executable("ffmpeg", pool.ffmpeg_path)
    if not ffmpeg:
        raise SubtitleError("ffmpeg not found")
    tracks = [asdict(a) for a in info.audio]
    audio = [choose_audio(tracks, s.outcome.language) for s in sources]
    if None in audio:
        raise SubtitleError("the video has no audio to compare with")
    wavs = {i: tmp / f"audio-{i}.wav" for i in set(audio)}
    if not replace.free_space_ok(str(tmp), int((info.duration_s or 0) * 32000 * len(wavs))):
        raise SubtitleError("not enough free space in the app's work folder")
    embedded = {s.stream_index: tmp / f"sub-{n}.srt" for n, s in enumerate(sources) if s.stream_index is not None}
    start, length = time.monotonic(), info.duration_s or 0

    def reading(position: float) -> None:
        part = min(1.0, position / length) if length else 0.0
        took = time.monotonic() - start
        progress(READING * part, round(took / part * (1 - part)) if part > 0.01 and took > 5 else None,
                 "reading the sound of the video")
    reading(0)
    with pool.media_lock(media["id"]):
        check()
        subsync.extract(ffmpeg, media["path"], wavs, embedded, register, progress=reading, check=check)
    vad = pool.setting("subtitle_vad", subsync.DEFAULT_VAD)
    budget = subfetch.Budget(pool.provider.max_candidates)
    for n, s in enumerate(sources):
        check()
        progress(READING + (1 - READING) * n / len(sources), None,
                 f"{'looking for' if s.download else 'comparing'} subtitle {n + 1} of {len(sources)}")
        try:
            if s.download:
                pick = subfetch.find_match(pool.subtitle_sources(automatic=True), media, lib, s.outcome.language,
                                           wavs[audio[n]], tmp, ffmpeg, vad, budget, register, check)
                name = subfetch.name_of(s.outcome.language)
                s.outcome.source = pick.source.name
                s.outcome.label = f"{name} from {pick.source.name}"
                s.outcome.title = f"{name} ({pick.source.name}{DOWNLOADED}"
                s.outcome.file = pick.file
                s.outcome.result = "downloaded"
                s.outcome.note = f"added {pick.release} ({pick.message})"
                continue
            source = embedded.get(s.stream_index)
            if s.path:
                source = tmp / f"sub-{n}{Path(s.path).suffix.lower()}"
                shutil.copyfile(s.path, source)
            out = tmp / f"out-{n}{source.suffix}"
            r = subsync.sync(wavs[audio[n]], source, out, ffmpeg, vad, register)
            verdict, message = subsync.judge(r)
            s.outcome.result = {"shift": "fixed", "in_sync": "in_sync"}.get(verdict, "unsure")
            if verdict == "shift":
                s.outcome.off = f"{abs(r.offset_s):.1f} seconds {'early' if r.offset_s > 0 else 'late'}" \
                    if abs(r.offset_s) >= 0.05 else "drifting away from the speech"
                s.outcome.file = tmp / f"add-{n}.srt"
                subsync.write_srt(out, s.outcome.file)
                message = f"synced copy added ({message})"
            elif s.wanted and (verdict == "in_sync" or s.outcome.forced and r.cues < subsync.MIN_CUES):
                s.outcome.file, s.outcome.result = tmp / f"add-{n}.srt", "included"
                subsync.write_srt(source, s.outcome.file)
                message = "added as you asked"
            elif verdict == "needs_review":
                message = f"no synced copy added: {message}"
            s.outcome.note = message
        except subfetch.NoMatch as e:
            s.outcome.result = "not_found"
            s.outcome.note = str(e)[:1000]
        except Exception as e:
            check()
            s.outcome.file, s.outcome.result = None, "failed"
            s.outcome.note = f"could not be checked: {str(e)[:300]}"


def summary(video: str, info: MediaInfo, outcomes: list[Outcome]) -> str:
    """The result of the check in plain words, for the Review page."""
    def name(o: Outcome) -> str:
        if not o.label.startswith("track "):
            return f"The file {o.label}"
        return f"The {subfetch.name_of(o.language)} text subtitle" if o.language else "A text subtitle"

    def several(result: str, one: str, many: str) -> None:
        found = [o for o in own if o.result == result]
        if len(found) > 3:
            said.append(f"{len(found)} text subtitles {many}")
        else:
            said.extend(f"{name(o)} {one.format(o.off)}" for o in found)
    own = [o for o in outcomes if not o.online]
    online = [o for o in outcomes if o.online]
    said: list[str] = []
    for o in online:
        if o.result == "downloaded":
            said.append(f"Added {subfetch.name_of(o.language)} text subtitles from {o.source}. "
                        "They match the speech.")
    several("fixed", "was {}, so a corrected copy was added.", "were out of step, so corrected copies were added.")
    several("included", "was added to the converted file.", "were added to the converted file.")
    several("in_sync", "already matches the speech.", "already match the speech.")
    several("unsure", "could not be matched to the speech, so no copy was added.",
            "could not be matched to the speech, so no copies were added.")
    several("failed", "could not be checked.", "could not be checked.")
    has_text = bool(own) or any(s.codec in TEXT_CODECS for s in info.subtitles)
    with contextlib.suppress(OSError):  # a shared folder may be gone for a moment
        has_text = has_text or bool(match_sidecars(video, _siblings(os.path.dirname(video))))
    missing = [subfetch.name_of(o.language) for o in online if o.result not in ("downloaded", "skipped")]
    if not has_text and not said:
        pictures = any(s.codec in tracks.PICTURE_SUBTITLES for s in info.subtitles)
        said.append("Only picture subtitles. No text version was found." if pictures else "No subtitles were found.")
    elif missing:
        said.append(f"No {' or '.join(missing)} text subtitles were found.")
    if any(o.result == "skipped" for o in outcomes):
        said.append("You skipped the rest of the check." if said else
                    "You skipped it, so the subtitles were not compared with the speech.")
    if any(o.result == "not_set_up" for o in online):
        said.append("No subtitle site was searched, because none is set up.")
    elif any(o.result == "failed" for o in online):
        said.append("The search on "
                    f"{next(o.source for o in online if o.result == 'failed')} could not be finished.")
    return " ".join(said) or "The text subtitles were already checked earlier."


def track_changes(info: MediaInfo, kept: list[int], saved: list[int], outcomes: list[Outcome]) -> str:
    """What happened to the subtitle tracks, for the Review page. Empty if nothing changed."""
    def count(indexes: list[int]) -> str:
        pictures = sum(info.subtitles[i].codec in tracks.PICTURE_SUBTITLES for i in indexes)
        return " and ".join(f"{n} {kind} track{'s' if n > 1 else ''}"
                            for n, kind in ((pictures, "picture"), (len(indexes) - pictures, "text")) if n)
    parts = []
    if removed := [i for i in range(len(info.subtitles)) if i not in kept]:
        parts.append(f"removed {count(removed)}")
    if added := [o.title or "a subtitle" for o in outcomes if o.file]:
        parts.append(f"added {', '.join(added)}")
    text = ", ".join(parts)
    text = f"{text[0].upper()}{text[1:]}." if text else ""
    if saved:
        names = sorted({subfetch.name_of(code) if (code := _lang(info.subtitles[i].language)) != "und"
                        else "unnamed language" for i in saved})
        names = names if len(names) < 5 else [f"{len(names)} languages"]
        text += f" Kept {count(saved)} ({', '.join(names)}), because nothing replaces " \
                f"{'it' if len(saved) == 1 else 'them'}."
    return text.strip()


def _merge_mkv(exe: str, video: Path, target: Path, added: list[Outcome], register, tag: str | None,
               advance: Callable[[float], None]) -> None:
    """With sparse original tracks FFmpeg can write entire batches of new cues hours too late."""
    cmd = [exe, "--gui-mode", "--disable-lacing", "-o", str(target)]
    with contextlib.ExitStack() as stack:
        if tag:
            with tempfile.NamedTemporaryFile(dir=video.parent, suffix=".xml", delete=False) as f:
                tags = Path(f.name)
                stack.callback(tags.unlink, missing_ok=True)
                f.write((f"<Tags><Tag><Targets/><Simple><Name>{converted.TAG}</Name>"
                         f"<String>{escape(tag)}</String></Simple></Tag></Tags>").encode())
            cmd += ["--global-tags", str(tags)]
        cmd.append(str(video))
        for o in added:
            cmd += ["--sub-charset", "0:UTF-8", "--language", f"0:{o.language or 'und'}",
                    "--track-name", f"0:{o.title or UNNAMED}", "--default-track-flag", "0:0",
                    "--forced-display-flag", f"0:{int(o.forced)}", str(o.file)]

        def update(line: str) -> None:
            if m := re.match(r"#GUI#progress (\d+)%", line):
                advance(int(m[1]) / 100)
        subsync._run(cmd, 4 * 3600, register, update)


class _LateSubtitle(SubtitleError):
    """The track exists but the player will not receive it in time."""


def _check_delivery(video: Path, ffprobe_path: str | None, first: int, added: list[Outcome], register,
                    advance: Callable[[float], None]) -> None:
    """Check physical packet order. Correct timestamps alone don't make a late packet playable."""
    exe = find_executable("ffprobe", ffprobe_path)
    if not exe:
        raise SubtitleError("ffprobe not found")
    info, raw = probe(str(video), ffprobe_path)
    streams = raw["streams"]
    indexes = [s["index"] for s in streams if s.get("codec_type") == "subtitle"][first:]
    if len(indexes) != len(added):
        raise SubtitleError("the new subtitle tracks are missing")
    video_index = next(s["index"] for s in streams if s.get("codec_type") == "video"
                       and not (s.get("disposition") or {}).get("attached_pic"))
    counts = dict.fromkeys(indexes, 0)
    latest, reported = 0.0, 0.0

    def packet(line: str) -> None:
        nonlocal latest, reported
        if not line.startswith("stream_index="):
            return
        fields = dict(x.split("=", 1) for x in line.split("|") if "=" in x)
        index = int(fields["stream_index"])
        if index != video_index and index not in counts:
            return
        if fields.get("pts_time", "N/A") == "N/A":
            return
        pts = float(fields["pts_time"])
        if index == video_index:
            latest = max(latest, pts)
            if info.duration_s and latest >= reported + 5:
                advance(min(1.0, latest / info.duration_s))
                reported = latest
        else:
            # Allow normal video frame reordering, but never minutes of late subtitles.
            if latest - pts > 2:
                raise _LateSubtitle(f"subtitle at {pts:.1f}s arrived {latest - pts:.1f}s late")
            counts[index] += 1

    subsync._run([exe, "-v", "error", "-show_entries", "packet=stream_index,pts_time",
                  "-of", "compact=p=0", str(video)], 4 * 3600, register, packet)
    for index, o in zip(indexes, added, strict=True):
        expected = sum(1 for e in subsync.load_subs(o.file) if not e.is_comment and e.text.strip())
        if not counts[index] or counts[index] != expected:
            raise SubtitleError(f"found {counts[index]} of {expected} lines for {o.title}")
    if not latest:
        raise SubtitleError("could not check subtitles against video packets")


def add_to_video(ffmpeg_path: str | None, ffprobe_path: str | None, video: Path, added: list[Outcome],
                 register, tag: str | None = None, progress=None) -> None:
    """Remux ``video`` with the new tracks at the end and our tag; on failure it is left as it was."""
    ffmpeg = find_executable("ffmpeg", ffmpeg_path)
    if not ffmpeg:
        raise SubtitleError("ffmpeg not found")
    if not replace.free_space_ok(str(video.parent), video.stat().st_size):
        raise SubtitleError("not enough free space in the temporary folder")
    info, raw = probe(str(video), ffprobe_path)
    first = len(info.subtitles)
    target = video.with_name(f"{video.stem}-subs{video.suffix}")
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-y", "-nostats", "-progress", "pipe:1",
           "-i", str(video)]
    for o in added:
        cmd += ["-f", "srt", "-i", str(o.file)]
    cmd += ["-map", "0"]
    for n in range(len(added)):
        cmd += ["-map", f"{n + 1}:0"]
    # "unofficial" is needed to copy the note that a video is in Dolby Vision.
    cmd += ["-map_metadata", "0", "-map_chapters", "0", "-c", "copy", "-strict", "unofficial"]
    if video.suffix == ".mkv":
        cmd += ["-default_mode", "passthrough"]
        if tag:
            cmd += ["-metadata", f"{converted.TAG}={tag}"]
    else:
        cmd += ["-map", "-0:d?"]  # the chapter track, which is made again from the chapters
        if tag:
            tags = {k.lower(): v for k, v in ((raw.get("format") or {}).get("tags") or {}).items()}
            comment = re.sub(r"( \| )?" + converted.TAG + "=[^|]*", "", tags.get("comment", "")).strip(" |")
            cmd += ["-metadata", "comment=" + " | ".join(x for x in (comment, f"{converted.TAG}={tag}") if x)]
    for n, o in enumerate(added, first):
        cmd += [f"-metadata:s:s:{n}", f"language={o.language or 'und'}", f"-metadata:s:s:{n}", f"title={o.title}",
                f"-disposition:s:{n}", "forced" if o.forced else "0"]
    start = time.monotonic()
    multi = video.suffix == ".mkv" and bool(added) and first + len(added) > 1
    merge = find_executable("mkvmerge") if multi else None
    share = 0.7 if added else 1.0

    def advance(part: float) -> None:
        if progress:
            spent = time.monotonic() - start
            progress(part, round(spent * (1 - part) / part) if part > 0.01 and spent > 3 else None)

    def read(line: str) -> None:
        key, _, value = line.partition("=")
        if info.duration_s and key == "out_time_us" and value.isdigit():
            advance(share * min(1.0, int(value) / 1e6 / info.duration_s))
    try:
        # Avoid the known sparse picture-track case up front. Keep FFmpeg's original
        # packet timings for other files, retrying only if the delivery check catches a delay.
        use_merge = merge and any(s.codec in tracks.PICTURE_SUBTITLES for s in info.subtitles)
        if not use_merge:
            subsync._run([*cmd, str(target)], 4 * 3600, register, read)
            if added:
                try:
                    _check_delivery(target, ffprobe_path, first, added, register,
                                    lambda part: advance(share + (1 - share) * part))
                except _LateSubtitle:
                    if not merge:
                        raise
                    target.unlink()
                    use_merge = True
                    start = time.monotonic()
        if use_merge:
            _merge_mkv(merge, video, target, added, register, tag, lambda part: advance(share * part))
            _check_delivery(target, ffprobe_path, first, added, register,
                            lambda part: advance(share + (1 - share) * part))
        for attempt in range(5):
            try:
                os.replace(target, video)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.15 * (attempt + 1))
    finally:
        target.unlink(missing_ok=True)
