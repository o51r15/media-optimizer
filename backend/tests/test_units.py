import json
import os

import pytest

from mediaopt import jobs, naming, paths, profiles, rules
from mediaopt.db import MIGRATIONS, Database
from mediaopt.engines import handbrake
from mediaopt.engines.ffprobe import parse_probe
from mediaopt.replace import Replacer, SourceChanged


# ---- naming ---------------------------------------------------------------
def test_parse_movie():
    p = naming.parse("Test Movie (2020)/Test Movie (2020) Bluray-1080p.mkv", "movies")
    assert (p.title, p.year) == ("Test Movie", 2020)


def test_parse_tv():
    p = naming.parse("The Show (2015)/Season 02/The Show - S02E05 - Name.mkv", "tv")
    assert (p.series, p.season, p.episode) == ("The Show", 2, 5)
    p = naming.parse("Show/Show.1x03.mkv", "tv")
    assert (p.season, p.episode) == (1, 3)


# ---- handbrake parsing ----------------------------------------------------
def test_progress_line():
    p = handbrake.parse_progress("Encoding: task 1 of 1, 42.17 % (88.10 fps, avg 90.02 fps, ETA 00h01m05s)")
    assert p.percent == 42.17 and p.fps == 88.10 and p.eta_s == 65
    assert handbrake.parse_progress("Encoding: task 1 of 2, 5.00 %").fps is None
    assert handbrake.parse_progress("random log") is None


def test_parse_encoders():
    help_text = """
   -e, --encoder <string>  Select video encoder:
                               x264
                               x265_10bit
                               nvenc_h265_10bit
       --encoder-preset <string>
"""
    encs = handbrake.parse_encoders(help_text)
    assert encs == ["x264", "x265_10bit", "nvenc_h265_10bit"]
    info = handbrake.HandBrakeInfo("hb", "1.9", encs)
    assert info.hardware_encoders == ["nvenc_h265_10bit"]
    assert not handbrake.is_hardware("svt_av1_10bit") and handbrake.is_hardware("vt_h265")


def test_build_command_keeps_tracks():
    cmd = handbrake.build_command("HandBrakeCLI", "in.mkv", "out.mkv", profiles.get("balanced"), "x265_10bit")
    assert "--all-audio" in cmd and "--all-subtitles" in cmd and "--markers" in cmd
    assert cmd[cmd.index("-q") + 1] == "22"
    nv = handbrake.build_command("HandBrakeCLI", "in", "out", profiles.get("balanced"), "nvenc_h265_10bit")
    assert nv[nv.index("-q") + 1] == "26"


def test_choose_encoder_requires_verified_gpu():
    prof = profiles.get("balanced")
    avail = ["x264", "x265", "x265_10bit", "nvenc_h265_10bit"]
    assert profiles.choose_encoder(prof, "auto", [], avail) == ("x265_10bit", "cpu")
    assert profiles.choose_encoder(prof, "auto", ["nvenc_h265_10bit"], avail) == ("nvenc_h265_10bit", "gpu")
    assert profiles.choose_encoder(prof, "cpu", ["nvenc_h265_10bit"], avail) == ("x265_10bit", "cpu")


# ---- ffprobe normalisation ------------------------------------------------
def _probe_json(**video):
    v = {"codec_type": "video", "codec_name": "hevc", "width": 3840, "height": 2160,
         "avg_frame_rate": "24000/1001", "pix_fmt": "yuv420p10le", **video}
    return {"format": {"format_name": "matroska,webm", "duration": "100.0", "bit_rate": "40000000", "size": "500"},
            "streams": [v,
                        {"codec_type": "audio", "codec_name": "truehd", "channels": 8, "tags": {"language": "eng"},
                         "disposition": {"default": 1}},
                        {"codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle",
                         "disposition": {"forced": 1}},
                        {"codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}}],
            "chapters": [{}, {}, {}]}


def test_probe_hdr_detection():
    assert parse_probe(_probe_json(color_transfer="smpte2084")).hdr == "HDR10"
    assert parse_probe(_probe_json(color_transfer="arib-std-b67")).hdr == "HLG"
    dv = _probe_json(color_transfer="smpte2084", side_data_list=[{"side_data_type": "DOVI configuration record"}])
    assert parse_probe(dv).hdr == "DV+HDR10"
    info = parse_probe(_probe_json())
    assert info.hdr is None and info.bit_depth == 10 and info.resolution == "2160p"
    assert info.video_stream_count == 1  # cover art ignored
    assert info.audio[0].codec == "truehd" and info.subtitles[0].forced and info.chapter_count == 3


def test_scope_resolution():
    assert parse_probe(_probe_json(width=1920, height=800)).resolution == "1080p"


# ---- rules ----------------------------------------------------------------
LIB = {"min_size_bytes": 0, "min_savings_pct": 20}
MEDIA = {"size_bytes": 30 * 2**30, "duration_s": 7200, "bitrate": 33_000_000, "width": 1920, "height": 1080,
         "fps": 23.976, "video_codec": "h264", "audio_codecs": "dts", "hdr": None}


def test_rules_eligible_and_estimate():
    d = rules.evaluate(MEDIA, LIB, profiles.get("balanced"))
    assert d.eligible and d.est_size_bytes < MEDIA["size_bytes"] * 0.5


def test_rules_dolby_vision_needs_review():
    d = rules.evaluate({**MEDIA, "hdr": "DV"}, LIB, profiles.get("balanced"))
    assert not d.eligible and d.status == "review_required"


def test_rules_efficient_source_is_a_choice():
    # 2 Mbps video + 1.5 Mbps DTS: already at balanced's target bits per pixel, so ~10% off the video.
    small = {**MEDIA, "video_codec": "hevc", "size_bytes": 3_500_000 * 7200 // 8, "bitrate": 3_500_000}
    d = rules.evaluate(small, LIB, profiles.get("balanced"))
    assert d.eligible
    assert d.est_size_bytes == pytest.approx((2_000_000 * 0.9 + 1_500_000) * 7200 / 8)


@pytest.mark.parametrize("profile", ["high_quality", "uhd_hdr"])
def test_estimate_matches_real_4k_remux(profile):
    """Measured: a 62.5 Mbps 4K HEVC remux became 16.97 GB with high_quality on NVENC."""
    remux = {"size_bytes": 55_081_599_577, "duration_s": 7045.014, "bitrate": 62_548_178, "width": 3840,
             "height": 2160, "fps": 23.976, "video_codec": "hevc", "audio_codecs": "ac3,dts,dts,truehd,ac3",
             "hdr": "HDR10"}
    d = rules.evaluate(remux, LIB, profiles.get(profile))
    assert d.eligible and d.est_size_bytes == pytest.approx(16_973_296_593, rel=0.25)


def test_rules_min_size_and_original():
    assert rules.evaluate(MEDIA, {**LIB, "min_size_bytes": 40 * 2**30}, profiles.get("balanced")).status == "skipped"
    assert rules.evaluate(MEDIA, LIB, profiles.get("original")).status == "skipped"


# ---- paths ----------------------------------------------------------------
def test_symlink_escape_blocked(tmp_path):
    lib = tmp_path / "lib"
    outside = tmp_path / "outside"
    lib.mkdir()
    outside.mkdir()
    (outside / "secret.mkv").write_bytes(b"x")
    try:
        os.symlink(outside / "secret.mkv", lib / "link.mkv")
    except OSError as e:
        if getattr(e, "winerror", None) == 1314:  # needs Developer Mode or admin rights
            pytest.skip("creating symlinks needs a privilege this Windows account lacks")
        raise
    assert not paths.is_within(lib / "link.mkv", lib)
    with pytest.raises(paths.PathOutsideLibrary):
        paths.ensure_within(lib / "link.mkv", lib)


@pytest.mark.skipif(os.name != "nt", reason="directory junctions are Windows-only")
def test_junction_escape_blocked(tmp_path):
    """Unlike symlinks, junctions need no privilege, so this always runs on Windows."""
    import _winapi

    lib = tmp_path / "lib"
    outside = tmp_path / "outside"
    lib.mkdir()
    outside.mkdir()
    (outside / "secret.mkv").write_bytes(b"x")
    _winapi.CreateJunction(str(outside), str(lib / "link"))
    assert (lib / "link" / "secret.mkv").exists()
    assert not paths.is_within(lib / "link" / "secret.mkv", lib)
    with pytest.raises(paths.PathOutsideLibrary):
        paths.ensure_within(lib / "link" / "secret.mkv", lib)


def test_incomplete_and_ignore():
    assert paths.looks_incomplete("movie.mkv.part")
    assert paths.looks_incomplete("movie.mkv.!qB")
    assert not paths.looks_incomplete("movie.mkv")
    assert paths.matches_ignore("Extras/Featurette.mkv", ["extras/*"])


# ---- database / queue -----------------------------------------------------
@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.db")
    d.execute("INSERT INTO libraries(name, kind, root_path) VALUES ('M','movies','/m')")
    for i in range(3):
        d.execute("INSERT INTO media_files(library_id, path, rel_path, size_bytes, mtime_ns) VALUES (1,?,?,100,1)",
                  (f"/m/{i}.mkv", f"{i}.mkv"))
    return d


def test_migrations_idempotent(tmp_path):
    p = tmp_path / "x.db"
    Database(p).close()
    d = Database(p)
    assert d.one("SELECT COUNT(*) n FROM schema_version")["n"] == len(MIGRATIONS)


def test_duplicate_jobs_prevented(db):
    r1 = jobs.enqueue(db, [1, 2])
    r2 = jobs.enqueue(db, [1])
    assert len(r1["added"]) == 2 and r2["added"] == [] and r2["skipped"][0]["reason"] == "already queued"


def test_queue_order_priority_and_move(db):
    jobs.enqueue(db, [1, 2, 3])
    db.execute("UPDATE jobs SET priority=5 WHERE media_id=3")
    first = jobs.claim_next(db, "cpu", lambda j: True)
    assert first["media_id"] == 3
    jobs.move(db, 2, 1)  # job for media 2 before job for media 1
    nxt = jobs.claim_next(db, "cpu", lambda j: True)
    assert nxt["media_id"] == 2


def test_restart_recovery_requeues(db):
    jobs.enqueue(db, [1])
    jobs.claim_next(db, "cpu", lambda j: True)
    jobs.set_status(db, 1, "converting")
    assert jobs.recover_after_restart(db) == 1
    assert db.one("SELECT status FROM jobs WHERE id=1")["status"] == "queued"


# ---- replacement journal --------------------------------------------------
def _files(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    orig = lib / "Movie.mp4"
    orig.write_bytes(b"ORIGINAL" * 1000)
    out = tmp_path / "out.mkv"
    out.write_bytes(b"NEW" * 100)
    st = orig.stat()
    return lib, orig, out, st


def test_replace_with_recovery(tmp_path):
    lib, orig, out, st = _files(tmp_path)
    r = Replacer(tmp_path / "journal").replace(1, str(orig), str(out), "auto_recovery", st.st_size,
                                               st.st_mtime_ns, library_root=str(lib))
    assert r["final"] == str(lib / "Movie.mkv")
    assert (lib / "Movie.mkv").read_bytes() == b"NEW" * 100
    assert not orig.exists()
    assert open(r["recovery_copy"], "rb").read() == b"ORIGINAL" * 1000
    assert not list((tmp_path / "journal").glob("*.json"))


def test_replace_aborts_if_source_changed(tmp_path):
    lib, orig, out, st = _files(tmp_path)
    orig.write_bytes(b"CHANGED")
    with pytest.raises(SourceChanged):
        Replacer(tmp_path / "journal").replace(1, str(orig), str(out), "auto_replace", st.st_size, st.st_mtime_ns)
    assert orig.read_bytes() == b"CHANGED"
    assert sorted(p.name for p in lib.iterdir()) == ["Movie.mp4"]


def test_replace_preserves_hardlink_partner(tmp_path):
    lib, orig, out, st = _files(tmp_path)
    seed = tmp_path / "seeding.mp4"
    os.link(orig, seed)
    st = orig.stat()
    Replacer(tmp_path / "journal").replace(1, str(orig), str(out), "auto_replace", st.st_size, st.st_mtime_ns)
    assert seed.read_bytes() == b"ORIGINAL" * 1000  # download client's copy untouched


@pytest.mark.parametrize("step,expect_original", [("staged", True), ("swapping", True), ("swapped", False)])
def test_crash_recovery(tmp_path, step, expect_original):
    lib, orig, out, st = _files(tmp_path)
    rep = Replacer(tmp_path / "journal")
    final = lib / "Movie.mkv"
    staged = Replacer.hidden(str(final), "staged")
    backup = Replacer.hidden(str(orig), "original")
    # Simulate the filesystem state at the moment of the crash.
    open(staged, "wb").write(out.read_bytes())
    if step in ("swapping", "swapped"):
        os.replace(orig, backup)
    if step == "swapped":
        os.replace(staged, final)
    (tmp_path / "journal" / "j.json").write_text(json.dumps({
        "id": "j", "job_id": 7, "original": str(orig), "output": str(out), "staged": staged, "backup": backup,
        "final": str(final), "mode": "auto_recovery", "recovery_dir": str(tmp_path / "rec"),
        "source_size": st.st_size, "source_mtime_ns": st.st_mtime_ns, "step": step, "started": 0}))
    actions = rep.recover_all()
    assert actions[0]["job_id"] == 7
    if expect_original:
        assert orig.read_bytes() == b"ORIGINAL" * 1000 and not final.exists()
    else:
        assert final.read_bytes() == b"NEW" * 100 and not orig.exists()
        assert len(list((tmp_path / "rec").iterdir())) == 1
    assert not os.path.exists(staged) and not os.path.exists(backup)


def test_original_is_deleted_only_when_the_new_file_is_complete(tmp_path, monkeypatch):
    from mediaopt import replace
    lib, orig, out, st = _files(tmp_path)
    real = os.replace

    def cut_short(a, b):
        real(a, b)
        if str(b).endswith("Movie.mkv"):
            open(b, "wb").write(b"NEW")
    monkeypatch.setattr(replace.os, "replace", cut_short)
    with pytest.raises(replace.ReplaceError, match="not complete"):
        Replacer(tmp_path / "journal").replace(1, str(orig), str(out), "auto_replace", st.st_size, st.st_mtime_ns)
    assert orig.read_bytes() == b"ORIGINAL" * 1000
    assert sorted(p.name for p in lib.iterdir()) == ["Movie.mp4"]


def test_original_in_use_is_deleted_at_the_next_start(tmp_path, monkeypatch):
    from mediaopt import replace
    lib, orig, out, st = _files(tmp_path)
    rep, remove = Replacer(tmp_path / "journal"), os.remove

    def in_use(path, *a, **k):
        if str(path).endswith("mediaopt-original"):
            raise PermissionError("in use")
        remove(path, *a, **k)
    monkeypatch.setattr(replace.time, "sleep", lambda s: None)
    monkeypatch.setattr(replace.os, "remove", in_use)
    r = rep.replace(7, str(orig), str(out), "auto_replace", st.st_size, st.st_mtime_ns)
    assert os.path.exists(r["not_deleted"]) and (lib / "Movie.mkv").read_bytes() == b"NEW" * 100
    assert "job_id" not in rep.recover_all()[0]  # still in use: nothing changes
    monkeypatch.setattr(replace.os, "remove", remove)
    assert rep.recover_all() == [{"job_id": 7, "action": "rolled forward"}]
    assert sorted(p.name for p in lib.iterdir()) == ["Movie.mkv"] and not rep.recover_all()


def test_ffprobe_version_is_read_once(monkeypatch, tmp_path):
    """Pages and the tray icon ask for the status every few seconds; that must not start a program each time."""
    from types import SimpleNamespace

    from mediaopt.engines import ffprobe
    exe, runs = tmp_path / "ffprobe.exe", []
    exe.write_bytes(b"1")

    def run(cmd, **kwargs):
        runs.append(cmd)
        return SimpleNamespace(stdout=b"ffprobe version 8.1 Copyright")
    monkeypatch.setattr(ffprobe.subprocess, "run", run)
    assert [ffprobe.version(str(exe)) for _ in range(3)] == ["8.1"] * 3
    assert len(runs) == 1
    assert ffprobe.version(str(tmp_path / "gone.exe")) is None
