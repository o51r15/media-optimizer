"""Synced copies of late subtitles are added to the converted file; originals stay as they are."""
import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from conftest import HAVE_ENGINES
from test_e2e import _media, _run_next, _setup

from mediaopt import subtracks
from mediaopt.engines import find_executable, subsync
from mediaopt.engines.ffprobe import AudioTrack, MediaInfo, SubtitleTrack, probe
from mediaopt.engines.verify import verify_output

needs_engines = pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")


def _convert(app_env, library, title, **lib):
    app, client, _ = _setup(app_env, library, sub="Subtitles", min_savings_pct=0, **lib)
    m = _media(client, title)
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in library.rglob("*") if p.is_file()}
    client.post("/api/queue", json={"media_ids": [m["id"]]})
    job = _run_next(app)
    assert job["status"] == "review_required", job["message"] + job["log"][-3000:]
    assert {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in before} == before  # sources byte-identical
    assert not list(app.state.pool.work_dir.glob("job-*-subs*"))  # temporary files are gone
    return app, client, job, probe(job["output_path"])[0]


def _starts(video, index, tmp_path):
    out = tmp_path / f"track{index}.srt"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-map", f"0:s:{index}", str(out)], check=True)
    return [e.start / 1000 for e in subsync.load_subs(out)]


def _expected(library):
    good = library / "Subtitles" / "Good Subs (2024)" / "Good Subs (2024).en.srt"
    return [e.start / 1000 for e in subsync.load_subs(good)]


@needs_engines
def test_late_embedded_track_gets_synced_copy(app_env, library, tmp_path):
    app, client, job, info = _convert(app_env, library, "Embedded Subs")
    good = _expected(library)
    assert [(s.language, s.title, s.default, s.forced) for s in info.subtitles][1] == ("eng", "Synced", False, False)
    assert len(info.subtitles) == 2
    assert _starts(job["output_path"], 0, tmp_path) == pytest.approx([t + 2.5 for t in good], abs=0.05)
    assert _starts(job["output_path"], 1, tmp_path) == pytest.approx(good, abs=0.3)
    assert "1 -> 2 (1 added)" in job["log"] and "PASS added subtitle languages match" in job["log"]
    assert "\nSubtitles: track 1 (eng): synced copy added (moved 2." in job["message"]

    r = client.post(f"/api/jobs/{job['id']}/approve")
    assert r.status_code == 200, r.text
    assert "\nSubtitles: track 1" in app.state.db.one("SELECT message FROM jobs WHERE id=?", (job["id"],))["message"]
    # converting the result again does not add another copy
    again = probe(r.json()["final"])[0]
    assert subtracks.find_sources(r.json()["final"], again) == []


@needs_engines
def test_late_sidecar_gets_synced_track(app_env, library, tmp_path):
    _, _, job, info = _convert(app_env, library, "Late Subs")
    assert [(s.language, s.title) for s in info.subtitles] == [("eng", "Synced")]
    assert _starts(job["output_path"], 0, tmp_path) == pytest.approx(_expected(library), abs=0.3)


@needs_engines
@pytest.mark.parametrize("title, lib, note", [
    ("Good Subs", {}, "already in sync"),
    ("Wrong Subs", {}, "no synced copy added: "),
    ("Embedded Subs", {"add_synced_subtitles": False}, None)])
def test_nothing_added(app_env, library, title, lib, note):
    _, _, job, info = _convert(app_env, library, title, **lib)
    assert len(info.subtitles) == (1 if title == "Embedded Subs" else 0)
    assert (note in job["message"]) if note else "Subtitles:" not in job["message"]


@needs_engines
def test_failed_sync_or_remux_does_not_fail_the_job(app_env, library, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("disk trouble")
    monkeypatch.setattr(subtracks, "add_to_video", broken)
    _, _, job, info = _convert(app_env, library, "Embedded Subs", protection_mode="auto_recovery")
    assert "Check the converted file before approving" in job["message"]
    assert len(info.subtitles) == 1 and "could not be added" in job["message"] and "disk trouble" in job["log"]


@needs_engines
def test_remux_changes_only_the_subtitles(library, tmp_path):
    """Streams, chapters and HDR data survive the extra step."""
    for title in ("Movies/HDR Sample (2021)/HDR Sample (2021).mkv", "Movies/Test Movie (2020)/Test Movie (2020).mkv"):
        video, srt = library / title, tmp_path / "x.srt"
        srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n", encoding="utf-8")

        def streams(path=video):
            return subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v", "-map", "0:a", "-c", "copy",
                                   "-f", "framemd5", "-"], check=True, capture_output=True).stdout
        before, info = streams(), probe(str(video))[0]
        added = subtracks.Outcome("x", "fra", "Full, \"odd\" = name (synced)", file=srt)
        subtracks.add_to_video(None, None, video, [added], lambda p: None)
        after = probe(str(video))[0]
        assert streams() == before
        assert (after.hdr, after.chapter_count, after.audio) == (info.hdr, info.chapter_count, info.audio)
        assert after.subtitles[:-1] == info.subtitles
        assert (after.subtitles[-1].title, after.subtitles[-1].language) == (added.title, "fra")


def _sparse_pgs(path):
    """A tiny picture at three minutes, followed by a clear screen."""
    import struct

    def segment(t, kind, data=b""):
        return struct.pack(">2sIIBH", b"PG", t * 90000, 0, kind, len(data)) + data
    screen = struct.pack(">HHB", 80, 80, 0x10)
    image = b"\x01\x01\x00\x00" * 2  # two white pixels and an end-of-line, twice
    path.write_bytes(
        segment(180, 0x16, screen + bytes.fromhex("0000 80 00 00 01 0000 00 00 0001 0001"))
        + segment(180, 0x17, bytes.fromhex("01 00 0001 0001 0002 0002"))
        + segment(180, 0x14, bytes.fromhex("00 00 01 eb 80 80 ff"))
        + segment(180, 0x15, bytes.fromhex("0000 00 c0 00000c 0002 0002") + image)
        + segment(180, 0x80)
        + segment(181, 0x16, screen + bytes.fromhex("0001 00 00 00 00"))
        + segment(181, 0x80)
    )


@needs_engines
@pytest.mark.parametrize("picture", [False, True])
def test_sparse_original_does_not_delay_synced_lines(tmp_path, picture):
    if not find_executable("mkvmerge"):
        pytest.skip("needs MKVToolNix")
    rare, full, video = tmp_path / "rare.srt", tmp_path / "full.srt", tmp_path / "movie.mkv"
    if picture:
        rare = tmp_path / "rare.sup"
        _sparse_pgs(rare)
    else:
        rare.write_text("1\n00:03:00,000 --> 00:03:01,000\nRare\n", encoding="utf8")
    times = list(range(2, 350, 2))

    def stamp(t):
        return f"00:{t // 60:02}:{t % 60:02},000"
    full.write_text("".join(f"{i}\n{stamp(t)} --> {stamp(t + 1)}\nLine {i}\n\n"
                            for i, t in enumerate(times, 1)), encoding="utf8")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=80x80:r=10:d=360",
                    *(["-itsoffset", "180"] if picture else []), "-i", str(rare), "-map", "0", "-map", "1",
                    "-c:v", "libx264", "-preset", "ultrafast",
                    "-g", "20", "-c:s", "copy", str(video)], check=True)
    added = subtracks.Outcome("full", "eng", "English (synced)", file=full)
    seen = []
    subtracks.add_to_video(None, None, video, [added], None, "2026-12-20; A & B", lambda p, _: seen.append(p))
    info = probe(str(video))[0]
    assert info.converted == ("2026-12-20", "A & B")
    assert len(info.subtitles) == 2 and info.subtitles[1].title == added.title
    assert any(0 < p <= 0.7 for p in seen) and any(p > 0.7 for p in seen)
    packets = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "packet=stream_index,pts_time",
                                       "-of", "csv=p=0", str(video)], text=True)
    clock, delivered, original = 0, [], []
    for line in packets.splitlines():
        index, pts, *_ = line.split(",")
        if index == "0":
            clock = float(pts)
        if index == "1":
            original.append(float(pts))
        if index == "2":
            delivered.append(float(pts))
            assert abs(clock - float(pts)) < 1
    assert original == ([180, 181] if picture else [180])
    assert info.subtitles[0].codec == ('hdmv_pgs_subtitle' if picture else 'subrip')
    assert delivered == times
    assert not list(tmp_path.glob("*.xml"))


@pytest.mark.parametrize("late, problem", [(True, "late"), (False, "1 of 2")])
def test_reject_bad_packet_delivery_before_replacing_work_file(tmp_path, monkeypatch, late, problem):
    video, srt = tmp_path / "clip.mkv", tmp_path / "sub.srt"
    video.write_bytes(b"handbrake")
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n\n2\n00:00:03,000 --> 00:00:04,000\nBye\n")
    added = subtracks.Outcome("subtitle", "eng", "English", file=srt)
    raw = {"streams": [{"index": 0, "codec_type": "video"}, {"index": 1, "codec_type": "subtitle"}]}
    monkeypatch.setattr(subtracks, "probe", lambda *_: (MediaInfo(duration_s=360), raw))
    monkeypatch.setattr(subtracks, "find_executable", lambda name, *_: None if name == "mkvmerge" else name)

    def fake_run(cmd, timeout, register, read):
        if cmd[0] == "ffmpeg":
            Path(cmd[-1]).write_bytes(b"bad")
        else:
            read("stream_index=1|pts_time=1.0")
            read("stream_index=0|pts_time=180.0")
            if late:
                read("stream_index=1|pts_time=3.0")

    monkeypatch.setattr(subsync, "_run", fake_run)
    with pytest.raises(subtracks.SubtitleError, match=problem):
        subtracks.add_to_video(None, None, video, [added], None)
    assert video.read_bytes() == b"handbrake" and not (tmp_path / "clip-subs.mkv").exists()


def test_find_sources(tmp_path):
    (tmp_path / "a.en.srt").write_text("x")
    (tmp_path / "a.mkv").write_text("x")
    subs = [SubtitleTrack("subrip", "rus", False, False, "Full"),
            SubtitleTrack("hdmv_pgs_subtitle", "eng", False, False),
            SubtitleTrack("subrip", "eng", False, False, "Full"),
            SubtitleTrack("subrip", "eng", False, False, "Full (synced)")]
    found = subtracks.find_sources(str(tmp_path / "a.mkv"), MediaInfo(subtitles=subs))
    assert [(s.stream_index, s.outcome.language, s.outcome.title) for s in found] == [
        (0, "rus", "Full (synced)"), (None, "eng", "Synced")]


def test_unreadable_source_is_reported_not_raised(tmp_path, app_env):
    app, _ = app_env
    info = MediaInfo(audio=[AudioTrack("ac3", None, 2, "eng", True)], subtitles=[SubtitleTrack("subrip", "eng", False,
                                                                                            False)])
    (tmp_path / "a.mkv").write_text("not a video")
    out = subtracks.prepare(app.state.pool, {"id": 1, "path": str(tmp_path / "a.mkv")},
                            {"add_synced_subtitles": 1, "download_subtitles": 0}, info, tmp_path / "t", lambda p: None)
    assert [o.file for o in out] == [None] and out[0].note.startswith("not checked: ")


def test_verify_counts_added_tracks(monkeypatch, tmp_path):
    f = tmp_path / "o.mkv"
    f.write_bytes(b"x")
    src = MediaInfo(duration_s=10, subtitles=[SubtitleTrack("subrip", "eng", False, False)])

    def check(langs, added):
        out = MediaInfo(duration_s=10, video_stream_count=1,
                        subtitles=[SubtitleTrack("subrip", x, False, False) for x in langs])
        monkeypatch.setattr("mediaopt.engines.verify.probe", lambda *a: (out, {}))
        monkeypatch.setattr("mediaopt.engines.verify.decode_check", lambda *a, **k: (True, ""))
        return verify_output(src, 100, str(f), {}, added_subtitles=added).ok
    assert check(["eng", "ger"], ["deu"]) and check(["eng"], [])
    assert not check(["eng"], ["deu"])  # missing
    assert not check(["eng", "fra"], ["deu"])  # wrong language
    assert not check(["fra", "deu"], ["deu"])  # original track changed


def test_library_setting(app_env, tmp_path):
    _, client = app_env
    (tmp_path / "m").mkdir()
    lib = client.post("/api/libraries", json={"name": "a", "kind": "movies", "root_path": str(tmp_path / "m")}).json()
    assert lib["add_synced_subtitles"] == 1
    assert client.patch(f"/api/libraries/{lib['id']}", json={"add_synced_subtitles": False}).json()[
        "add_synced_subtitles"] == 0
    assert json.loads(client.get("/api/libraries").text)[0]["add_synced_subtitles"] == 0


def test_srt_is_written_as_utf8(tmp_path):
    a, b = tmp_path / "a.srt", tmp_path / "b.srt"
    a.write_bytes("1\n00:00:01,000 --> 00:00:02,000\nCafé\n".encode("cp1252"))
    subsync.write_srt(a, b)
    assert "Café" in Path(b).read_text(encoding="utf-8")


# ---- the check chosen on the Convert screen --------------------------------------
def _ask(app_env, library, title, check, **lib):
    app, client, _ = _setup(app_env, library, sub="Subtitles", min_savings_pct=0, **lib)
    m = _media(client, title)
    client.post("/api/queue", json={"media_ids": [m["id"]], "check_subtitles": check})
    job = _run_next(app)
    assert job["status"] == "review_required", job["message"] + job["log"][-3000:]
    line = next((x for x in job["message"].split("\n") if x.startswith("Subtitle check: ")), None)
    return job, probe(job["output_path"])[0], line


@needs_engines
def test_check_overrides_the_library(app_env, library):
    _, info, line = _ask(app_env, library, "Late Subs", True, add_synced_subtitles=False)
    assert [(s.language, s.title) for s in info.subtitles] == [("eng", "Synced")]
    assert line.startswith("Subtitle check: The file Late Subs (2024).en.srt was ")
    assert "a corrected copy was added" in line
    assert "seconds late" in line and "No subtitle site was searched" not in line  # it has English text


@needs_engines
def test_check_can_be_left_out(app_env, library):
    _, info, line = _ask(app_env, library, "Late Subs", False, add_synced_subtitles=True)
    assert info.subtitles == [] and line is None


@needs_engines
def test_check_without_any_subtitles(app_env, library):
    next((library / "Subtitles" / "Late Subs (2024)").glob("*.srt")).unlink()
    _, info, line = _ask(app_env, library, "Late Subs", True)
    assert info.subtitles == []
    assert line == "Subtitle check: No subtitles were found. No subtitle site was searched, because none is set up."


def test_summary_in_plain_words(tmp_path):
    video = str(tmp_path / "a.mkv")
    pgs = SubtitleTrack("hdmv_pgs_subtitle", "eng", False, False)
    srt = SubtitleTrack("subrip", "eng", False, False)

    def say(subs, *outcomes):
        return subtracks.summary(video, MediaInfo(subtitles=subs), list(outcomes))

    def online(result):
        return subtracks.Outcome("English from OpenSubtitles", "eng", None, result=result, online=True)

    def own(result, off="", label="track 1 (eng)"):
        return subtracks.Outcome(label, "eng", None, result=result, off=off)
    assert say([pgs]) == say([pgs], online("not_found")) == "Only picture subtitles. No text version was found."
    assert say([pgs], online("downloaded")) == "Added English text subtitles from OpenSubtitles. They match the speech."
    assert say([pgs], online("failed")).endswith("The search on OpenSubtitles could not be finished.")
    assert say([srt], own("fixed", "2.3 seconds late")) == \
        "The English text subtitle was 2.3 seconds late, so a corrected copy was added."
    assert say([srt], own("in_sync")) == "The English text subtitle already matches the speech."
    assert say([srt] * 5, *[own("in_sync")] * 5) == "5 text subtitles already match the speech."
    assert "could not be matched" in say([], own("unsure", label="a.srt"))
    assert say([srt]) == "The text subtitles were already checked earlier."


@needs_engines
def test_preview_counts_subtitle_kinds(app_env, library):
    app, client, _ = _setup(app_env, library, sub="Subtitles", min_savings_pct=0)
    items = client.get("/api/media").json()["items"]
    late = next(m for m in items if m["title"] == "Late Subs")

    def ask(**kw):
        return client.post("/api/queue/preview", json={"media_ids": [m["id"] for m in items], **kw}).json()

    def count(r):
        return {k: r["subtitles"].get(k, 0) + r["little_subtitles"].get(k, 0) for k in ("text", "picture", "none")}
    r = ask()
    assert r["opensubtitles"] is False and r["libraries"][0]["adds_subtitles"] is True
    text = count(r)["text"]
    assert text and count(r)["picture"] == 0
    app.state.db.execute("UPDATE subtitles SET codec='hdmv_pgs_subtitle' WHERE media_id=?", (late["id"],))
    assert count(ask()) == {**count(r), "text": text - 1, "picture": 1}


def test_retry_keeps_the_choice(app_env, tmp_path):
    from mediaopt import jobs
    db = app_env[0].state.db
    db.execute("INSERT INTO libraries(id, name, kind, root_path) VALUES (1, 'm', 'movies', 'x')")
    db.execute("INSERT INTO media_files(id, library_id, path, rel_path, size_bytes, mtime_ns) VALUES (1,1,'a','a',1,1)")
    jid = jobs.enqueue(db, [1], "balanced", check_subtitles=False)["added"][0]
    jobs.set_status(db, jid, "cancelled")
    jobs.retry(db, jid)
    assert [r["check_subtitles"] for r in db.query("SELECT check_subtitles FROM jobs")] == [0, 0]
