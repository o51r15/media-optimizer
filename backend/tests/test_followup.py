"""0.1.7.5 follow-up checks. All media, paths and service operations are disposable or simulated."""
import codecs
import io
import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_movein import _job, _library, _video
from test_replacement_safety import _pending

from mediaopt import custom_profiles, engines, jobs, movein, naming, profiles, subfetch, worker
from mediaopt.db import Database
from mediaopt.engines import handbrake, subsync, verify
from mediaopt.engines.ffprobe import AudioTrack, MediaInfo
from mediaopt.providers import opensubtitles
from mediaopt.providers.base import Candidate, UnusableFile
from mediaopt.replace import Journal


@pytest.mark.parametrize("name,title,year", [
    ("Movie.2019.1920x1080", "Movie", 2019), ("Movie.1920x1080", "Movie", None),
    ("Movie.2015.[1920x1080]", "Movie", 2015), ("Movie.2048x1080", "Movie", None),
    ("Example.2010.1080p.H264-SPARKS2020", "Example", 2010),
    ("Example.2010.Team2020", "Example", 2010), ("1917 (2019)", "1917", 2019),
    ("Movie 2049 (2017)", "Movie 2049", 2017),
])
def test_release_year(name, title, year):
    result = naming.parse(name + ".mkv", "movies")
    assert (result.title, result.year) == (title, year)


def test_cancel_releases_both_locks(app_env, tmp_path, monkeypatch):
    app, _ = app_env
    pool = app.state.pool
    jid, _, _ = _pending(tmp_path, pool.db)
    jobs.set_status(pool.db, jid, "converting")
    pool._procs[jid] = object()
    calls = []

    def unlocked(*args):
        assert not pool._lock.locked() and not pool.db._conn.in_transaction
        calls.append(args)

    monkeypatch.setattr(worker, "_terminate", unlocked)
    monkeypatch.setattr(worker, "_suspend", unlocked)
    assert pool.cancel(jid) and len(calls) == 2 and jid in pool._cancel


@pytest.mark.parametrize("stop", [True, False])
def test_cancel_during_process_creation(app_env, monkeypatch, stop):
    app, _ = app_env
    pool = app.state.pool
    killed = []
    proc = SimpleNamespace(stdout=io.BytesIO(), stderr=io.BytesIO(), wait=lambda: 1)

    def launch(*args, **kwargs):
        if stop:
            pool._stop.set()
        else:
            pool._cancel.add(8)
        return proc

    monkeypatch.setattr(worker.subprocess, "Popen", launch)
    monkeypatch.setattr(worker, "_terminate", killed.append)
    with pytest.raises(RuntimeError if stop else worker.Cancelled):
        pool._encode(8, ["test"], lambda line: None)
    assert killed == [proc] and 8 not in pool._procs


def test_resolve_changed_extension_and_stale_rows(app_env, tmp_path):
    app, client = app_env
    pool = app.state.pool
    db = pool.db
    jid, final, out = _pending(tmp_path, db)
    src = final.with_suffix(".mp4")
    db.execute("UPDATE media_files SET path=?", (str(src),))
    jobs.set_status(db, jid, "failed", replacement_state="deferred")
    for suffix in (".mkv", ".MKV"):
        _video(db, 1, str(final.with_suffix(suffix)), missing=1)
    record = Journal("change", jid, str(src), str(out), str(src)+".stage", str(src)+".backup",
                     str(final), "auto_recovery", None, 10, 1, step="swapped")
    pool.replacer._write(record)
    url = f"/api/jobs/{jid}/resolve?inspected=true"
    Path(record.backup).write_bytes(b"backup")
    assert client.post(url).status_code == 409
    assert db.one("SELECT path FROM media_files WHERE id=1")["path"] == str(src)
    Path(record.backup).rename(tmp_path / "safe")
    assert client.post(url).status_code == 200
    assert db.one("SELECT path FROM media_files WHERE id=1")["path"] == str(final)
    stale = db.query("SELECT path FROM media_files WHERE missing=1")
    assert sum(".missing-" in row["path"] for row in stale) == (2 if sys.platform == "win32" else 1)
    assert final.exists() and (tmp_path / "safe").read_bytes() == b"backup"


def test_subtitle_journal_blocks_removal(app_env, tmp_path):
    app, client = app_env
    lid = _library(app.state.db, str(tmp_path))
    original = str(tmp_path / "sample.srt")
    rep = app.state.pool.replacer
    rep._write(Journal("sidecar", 0, original, "work", "stage", "backup", original, "auto_recovery", None, 1, 1))
    assert client.delete(f"/api/libraries/{lid}").status_code == 409
    assert rep.pending(0)


def test_subtitle_restart_keeps_source_stats_and_handles_offline_work(app_env, tmp_path, monkeypatch):
    app, _ = app_env
    db = app.state.db
    mid = _video(db, _library(db, str(tmp_path)), str(tmp_path / "Film.mkv"))
    for i in (1, 2):
        work, dest = tmp_path / f"work{i}.srt", tmp_path / f"result{i}.srt"
        for p in (work, dest):
            p.write_text("copy")
        db.execute("INSERT INTO subtitles(media_id,kind,path,work_path,output_path,status,size_bytes,mtime_ns,"
                   "codec,is_text) VALUES (?,'sidecar',?,?,?,'applying',7,9,'subrip',1)",
                   (mid, str(tmp_path / f"{i}.srt"), str(work), str(dest)))
    original = worker.replace.sha256_file

    def digest(p):
        if "work1.srt" in str(p):
            raise OSError("offline")
        return original(p)

    monkeypatch.setattr(worker.replace, "sha256_file", digest)
    app.state.subs.start()
    app.state.subs.stop()
    rows = db.query("SELECT * FROM subtitles ORDER BY id")
    assert rows[0]["status"] == "needs_review" and Path(rows[0]["work_path"]).exists()
    assert rows[1]["status"] == "synced" and (rows[1]["size_bytes"], rows[1]["mtime_ns"]) == (7, 9)


def test_plex_retry_keeps_source_and_row(app_env, tmp_path, monkeypatch):
    app, client = app_env
    db, pool = app.state.db, app.state.pool
    mid = _video(db, _library(db, str(tmp_path)), str(tmp_path / "Film.mkv"), title="Film")
    sid = db.execute("INSERT INTO subtitles(media_id,kind,path,language,origin,status,request,codec,is_text) "
                     "VALUES (?,'sidecar',?,'eng','online','failed',?,'subrip',1)",
                     (mid, str(tmp_path / "Film.en.srt"), json.dumps({"source": "plex"}))).lastrowid
    calls = []
    plex = SimpleNamespace(id="plex", name="Plex", automatic=False, search=lambda q: calls.append(q) or [])
    monkeypatch.setattr(pool, "subtitle_sources", lambda automatic=False: [] if automatic else [plex])
    assert client.post(f"/api/subtitles/{sid}/retry").status_code == 200
    assert not app.state.subs.bulk.running()
    assert app.state.subs.run_next()
    assert len(calls) == 1 and db.one("SELECT status FROM subtitles WHERE id=?", (sid,))["status"] == "not_found"


def test_windows_cancel_prevents_extraction_retries(tmp_path, monkeypatch):
    calls = []

    def fail(*args):
        calls.append(args[0])
        error = subsync.SyncError("stopped")
        error.returncode = 1
        raise error

    def check():
        if calls:
            raise worker.Cancelled()

    monkeypatch.setattr(subsync, "_run", fail)
    with pytest.raises(worker.Cancelled):
        subsync.extract("ffmpeg", "x", {0: tmp_path/"audio"}, {0: tmp_path/"sub"}, check=check)
    assert len(calls) == 1


def test_bad_embedded_track_still_extracts_audio(tmp_path, monkeypatch):
    def run(cmd, *args):
        if "0:s:0" in cmd:
            error = subsync.SyncError("bad subtitle")
            error.returncode = 1
            raise error
        Path(cmd[-1]).write_bytes(b"audio")

    monkeypatch.setattr(subsync, "_run", run)
    subsync.extract("ffmpeg", "x", {0: tmp_path/"audio"}, {0: tmp_path/"sub"})
    assert (tmp_path/"audio").read_bytes() == b"audio" and not (tmp_path/"sub").exists()


def test_damaged_legacy_text(monkeypatch):
    with pytest.raises(subsync.SyncError):
        subsync.decode_text(codecs.BOM_UTF16_LE + b"x")
    monkeypatch.setattr(subsync.chardet, "detect", lambda raw: {"confidence": 0})
    assert subsync.decode_text(b"caf\xe9\x81") == "caf\u00e9\ufffd"


def test_malformed_cache_is_a_miss(tmp_path, monkeypatch):
    c = Candidate(1, "one", False, False, 0, 0)
    (tmp_path/"1.srt").write_bytes(b"bad --> \x81")

    def fail(*a):
        raise UnusableFile("corrupt")

    monkeypatch.setattr(opensubtitles, "save_srt", fail)
    assert opensubtitles.OpenSubtitles.cached(SimpleNamespace(cache_dir=tmp_path), c) is None


def test_candidate_cache_error_continues(tmp_path):
    tried = []

    def cached(c):
        tried.append(c.file_id)
        raise OSError("unavailable")

    site = SimpleNamespace(id="source", warning=None, cached=cached)
    offers = [(site, Candidate(i, str(i), False, False, 0, 0)) for i in (1, 2)]
    with pytest.raises(subfetch.NoMatch):
        subfetch.first_match(offers, ["source"], {}, tmp_path/"a", tmp_path, "ff", "vad", subfetch.Budget(1))
    assert tried == [1, 2]


@pytest.mark.parametrize("codec", ["truehd", "dts", "flac", "mlp", "pcm_s24le"])
def test_only_selected_multichannel_audio_matters(codec):
    p = custom_profiles.build(custom_profiles.ProfileIn(name="sample", container="av_mp4", audio_languages=["eng"]))
    info = MediaInfo(audio=[AudioTrack("aac", None, 2, "eng", True), AudioTrack(codec, None, 8, "fra", False)])
    handbrake.build_command("hb", "in", "out", p, "x265_10bit", info)
    with pytest.raises(ValueError, match="7.1"):
        handbrake.build_command("hb", "in", "out", {**p, "audio_languages": ["fra"]}, "x265_10bit", info)


def test_h264_override_matches_requested_codec():
    p = profiles.get("uhd_hdr@h264")
    assert not p.get("requires_10bit") and p["bit_depth"] == 8
    assert profiles.choose_encoder(p, "cpu", [], [])[0] == "x264"


def test_unspecified_hdr_primaries(tmp_path, monkeypatch):
    src = MediaInfo(duration_s=90, video_stream_count=1, width=1920, height=1080, bit_depth=10, hdr="HDR10",
                    color_transfer="smpte2084", color_primaries="unknown")
    out = tmp_path / "sample.mkv"
    out.write_bytes(b"new")
    monkeypatch.setattr(verify, "probe", lambda *a: (replace(src, color_primaries="bt2020"), {}))
    monkeypatch.setattr(verify, "decode_check", lambda *a, **kw: (True, ""))
    assert verify.verify_output(src, 100, str(out), {}).ok


def test_same_completed_job_is_imported_once(tmp_path):
    dbs = [Database(tmp_path / f"app{i}.db") for i in range(2)]
    for db in dbs:
        mid = _video(db, _library(db, str(tmp_path)), str(tmp_path/"movie.mkv"))
        _job(db, mid, "completed", "2026-01-01", finished_at="2026-01-02", replacement_state="retained")
    movein.merge(*dbs, {})
    assert len(dbs[0].query("SELECT * FROM jobs")) == 1
    for db in dbs:
        db.close()


def test_non_windows_service_path(monkeypatch):
    monkeypatch.setenv("MEDIAOPT_SERVICE", "1")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(engines.shutil, "which", lambda _: "/usr/bin/ffmpeg")
    assert engines.find_executable("ffmpeg") == "/usr/bin/ffmpeg"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows service")
def test_service_refuses_journals_before_install(tmp_path, monkeypatch):
    from mediaopt import service
    monkeypatch.setenv("MEDIAOPT_DATA_DIR", str(tmp_path))
    (tmp_path/"journal").mkdir()
    (tmp_path/"journal"/"work.json").write_text("{}")
    calls = []
    monkeypatch.setattr(service, "command", calls.append)
    with pytest.raises(RuntimeError, match="recovery"):
        service.change_mode("service")
    assert calls == []
