"""Regression checks for the Windows 0.1.7.4 review. Use only generated data."""
import json
from dataclasses import replace

import httpx
import pytest
from test_movein import _job, _library, _video
from test_replacement_safety import _pending

from mediaopt import converted, jobs, naming, pathmap, profiles, subtitles, subtracks, tracks, worker
from mediaopt.__main__ import make_server
from mediaopt.config import Settings
from mediaopt.engines import dynamic_hdr, ffprobe, handbrake, verify
from mediaopt.engines.ffprobe import AudioTrack, MediaInfo, SubtitleTrack
from mediaopt.providers import base, http
from mediaopt.replace import Replacer


def test_loopback_is_mandatory(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAOPT_ALLOW_REMOTE", "1")
    with pytest.raises(SystemExit, match="localhost"):
        make_server(Settings(data_dir=tmp_path, host="0.0.0.0"))


def test_browser_request_policy(app_env):
    _, client = app_env
    api = "/api/folders/suggestions"
    assert client.post(api, headers={"origin": "https://other.invalid"}).status_code == 403
    assert client.post(api, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert client.get("/api/settings", headers={"host": "other.invalid"}).status_code == 400
    assert client.get("/api/settings", headers={"origin": "http://testserver"}).status_code == 200


def test_settings_limits_and_folders(app_env, tmp_path):
    _, client = app_env
    assert client.put("/api/settings/watch_rescan_minutes", json={"value": True}).status_code == 400
    for url in ("/api/events", "/api/media", "/api/history", "/api/subtitles"):
        assert client.get(url + "?limit=-1").status_code == 422
    assert client.patch("/api/libraries/420", json={"name": "No"}).status_code == 404
    a, b = tmp_path / "A", tmp_path / "B"
    a.mkdir()
    b.mkdir()
    for folder in (a, b):
        item = client.post("/api/libraries", json={"root_path": str(folder), "name": folder.name,
                                                  "kind": "movies", "temp_path": "  "}).json()
        assert not item["temp_path"] and isinstance(item["ignore_patterns"], list)
    url = f"/api/libraries/{item['id']}"
    assert client.patch(url, json={"recovery_path": str(a / "hidden")}).status_code == 400


@pytest.mark.parametrize("embedded", [True, False])
def test_forced_subtitles_do_not_replace_full_dialogue(tmp_path, embedded):
    video = tmp_path / "Example.mkv"
    info = MediaInfo(subtitles=[SubtitleTrack("hdmv_pgs_subtitle", "eng", False, False)])
    if embedded:
        info.subtitles.append(SubtitleTrack("subrip", "eng", True, False))
    else:
        (tmp_path / "Example.en.forced.srt").touch()
    [source] = subtracks.find_sources(str(video), info)
    assert source.outcome.forced
    added = [] if source.outcome.forced else ["eng"]
    keep, _ = tracks.decide_subtitles({}, info.subtitles, {"mode": "text"}, added)
    assert 0 in keep


def test_cancel_precedes_auto_swap(app_env, tmp_path):
    app, _ = app_env
    jid, src, out = _pending(tmp_path, app.state.db)
    jobs.set_status(app.state.db, jid, "verifying")
    assert app.state.pool.cancel(jid)
    with pytest.raises(worker.Cancelled):
        app.state.pool.finish_replacement(jid, "auto_replace")
    assert src.read_bytes() == b"original-Movie" and out.exists()


def test_interrupted_save_returns_to_review(app_env, tmp_path):
    app, client = app_env
    jid, _, _ = _pending(tmp_path, app.state.db)
    jobs.set_status(app.state.db, jid, "verifying", replacement_state="saving", output_size=None)
    app.state.pool.startup_recovery()
    result = client.get(f"/api/jobs/{jid}").json()
    assert result["status"] == "review_required" and result["output_size"] == 5
    assert client.delete("/api/libraries/1").status_code == 409


def test_stale_destination_preserves_history(app_env, tmp_path):
    app, _ = app_env
    db = app.state.db
    jid, src, _ = _pending(tmp_path, db)
    mp4 = src.with_suffix(".mp4")
    src.rename(mp4)
    db.execute("UPDATE media_files SET path=?", (str(mp4),))
    missing = _video(db, 1, str(src), missing=1)
    old = _job(db, missing, "failed", "2025-01-01")
    app.state.pool.finish_replacement(jid, "auto_recovery")
    assert src.read_bytes() == b"Movie"
    assert db.one("SELECT media_id FROM jobs WHERE id=?", (old,))["media_id"] == missing
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "completed"


def test_manual_resolution_requires_acknowledgement(app_env, tmp_path):
    app, client = app_env
    jid, _, _ = _pending(tmp_path, app.state.db)
    jobs.set_status(app.state.db, jid, "failed", replacement_state="deferred")
    url = f"/api/jobs/{jid}/resolve"
    assert client.post(url).status_code == 409
    assert client.post(url + "?inspected=true").status_code == 200
    assert app.state.db.one("SELECT replacement_state FROM jobs")["replacement_state"] == "resolved"


def test_subtitle_publication_preserves_competing_file(tmp_path):
    src, dst = tmp_path / "new", tmp_path / "Movie.srt"
    src.write_text("new")
    dst.write_text("other")
    legacy = tmp_path / ".Movie.srt.mediaopt-staged"
    legacy.write_text("interrupted")
    with pytest.raises(FileExistsError):
        subtitles._place(str(src), str(dst))
    assert dst.read_text() == "other"
    dst.unlink()
    subtitles._place(str(src), str(dst))
    assert dst.read_text() == "new" and legacy.read_text() == "interrupted"


def test_replacement_requires_library_path(tmp_path):
    root = tmp_path / "library"
    root.mkdir()
    with pytest.raises(ValueError, match="outside"):
        Replacer(tmp_path / "journal").replace(1, str(tmp_path / "elsewhere.mkv"), "new.mkv",
                                               "auto_replace", 0, 0, library_root=str(root))


@pytest.mark.parametrize("fmt", ["p010le", "gray10le", "yuv420p10le"])
def test_hdr_hlg_and_unavailable_duration(fmt):
    stream = {"codec_type": "video", "pix_fmt": fmt, "color_transfer": "arib-std-b67", "avg_frame_rate": "1000/1",
              "side_data_list": [{"side_data_type": "DOVI configuration record", "dv_profile": 8}]}
    info = ffprobe.parse_probe({"streams": [stream], "format": {"duration": "N/A"}})
    assert info.hdr == "DV+HLG" and info.bit_depth == 10
    assert info.duration_s is None and info.fps is None


@pytest.mark.parametrize("changes,ok", [({"bit_depth": 8}, False), ({"color_primaries": "bt709"}, False),
                                         ({"height": 200}, False), ({"height": 1068, "width": 1900}, True)])
def test_hdr_and_resolution(tmp_path, monkeypatch, changes, ok):
    src = MediaInfo(duration_s=90, video_stream_count=1, width=1920, height=1080, bit_depth=10, hdr="HDR10",
                    color_transfer="smpte2084", color_primaries="bt2020")
    out = tmp_path / "sample.mkv"
    out.write_bytes(b"new")
    monkeypatch.setattr(verify, "probe", lambda *a: (replace(src, **changes), {}))
    monkeypatch.setattr(verify, "decode_check", lambda *a, **kw: (True, ""))
    assert verify.verify_output(src, 100, str(out), {}).ok is ok


def test_hdr_timestamps(tmp_path, monkeypatch):
    monkeypatch.setattr(dynamic_hdr.subsync, "_run", lambda *a: "0.000\nN/A\n0.083")
    with pytest.raises(dynamic_hdr.DynamicHdrError):
        dynamic_hdr._video_times(tmp_path, "ffprobe", None)
    assert dynamic_hdr.skipped([0, 0, 41], [0, 41]) is None
    dynamic_hdr.track_options({}, [-10, 31.678], tmp_path)
    assert (tmp_path / "times.txt").read_text().splitlines()[1:] == ["0.000000", "41.678000"]


def test_preserving_channels_and_depth():
    assert profiles.choose_encoder({"requires_10bit": True}, "cpu", [], ["x265"])[0] != "x265"
    assert "vce_av1" not in profiles.gpu_encoders("av1", 10)
    assert not tracks.is_lossless("dts", "DTS-HD HRA")
    assert tracks.mixdown(4)[1] == 4
    assert tracks._wanted("nob", ["nor"])
    audio = [AudioTrack("pcm_s24le", None, 8, "eng", True)]
    cmd = handbrake.build_command("hb", "in", "out", profiles.get("balanced"), "x265_10bit", MediaInfo(audio=audio))
    assert cmd[cmd.index("--audio-fallback") + 1] == "flac24"


def test_legacy_subtitle_encoding_and_size_limit(tmp_path, monkeypatch):
    data = "1\n00:00:00,000 --> 00:00:01,000\nПривет\n\n".encode("cp1251")
    path = base.save_srt(data, ".srt", "rus", tmp_path / "movie.srt")
    assert "Привет" in path.read_text(encoding="utf-8")
    with pytest.raises(base.UnusableFile):
        base.save_srt(b"<html>oops</html>", ".srt", "eng", path)
    monkeypatch.setattr(http, "MAX_SUBTITLE_BYTES", 10)
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=b"x" * 11))
    with pytest.raises(http.ServiceError, match="more than"):
        http.call("test", "https://example.invalid", "GET", "/", {}, transport, raw=True)


def test_move_obeys_priority(app_env, tmp_path):
    app, _ = app_env
    db = app.state.db
    lib = _library(db, str(tmp_path))
    for p in (1, 4):
        _job(db, _video(db, lib, str(tmp_path / str(p))), "queued", "2026", priority=p)
    with pytest.raises(jobs.QueueError):
        jobs.move(db, 1, 444)
    jobs.move(db, 1, 2)
    assert [row["id"] for row in jobs.list_jobs(db)] == [1, 2]


def test_manual_preview_reflects_picture_track_selection_without_queuing(app_env, tmp_path):
    app, client = app_env
    db = app.state.db
    track = {"codec": "hdmv_pgs_subtitle", "language": "eng", "forced": False, "default": False}
    mid = _video(db, _library(db, str(tmp_path)), str(tmp_path / "Example.mkv"),
                 probe_json=json.dumps({"audio": [], "subtitles": [track]}))
    body = {"media_ids": [mid], "subtitle_tracks": "choose", "custom": {"name": "test", "container": "av_mp4"}}
    for keep in ([0], []):
        response = client.post("/api/queue/preview", json={**body, "keep_tracks": keep})
        assert response.status_code == 200, response.text
        assert bool(response.json()["blocked"]) == bool(keep)
    assert not db.query("SELECT * FROM jobs")


def test_path_and_name_parsing():
    pathmap.same_drives({"T": r"\\example\share\shows"})
    try:
        assert pathmap.under_root(r"\\example\share\shows\A.mkv", "T:\\") == r"T:\A.mkv"
    finally:
        pathmap.same_drives({})
    assert naming.parse("Movie 2049 (2017).mkv", "movies").title == "Movie 2049"
    assert naming.parse("1917 (2019).mkv", "movies").title == "1917"
    show = naming.parse("TV/Show/Season 2025/Show S2025E02.mkv", "tv")
    assert (show.series, show.season) == ("Show", 2025)
    assert converted.original_stem("Already Optimized.mkv", " - converted") is None
    assert converted.read_tag({converted.TAG: converted.tag_value("A | B")})[1] == "A | B"
