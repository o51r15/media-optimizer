"""End-to-end: real HandBrakeCLI / FFprobe / FFmpeg on a synthetic library."""
import os
import subprocess
from pathlib import Path

import pytest
from conftest import HAVE_ENGINES

from mediaopt import jobs
from mediaopt.engines.ffprobe import probe

pytestmark = [pytest.mark.engines, pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")]


def _setup(app_env, library, kind="movies", sub="Movies", **lib):
    app, client = app_env
    body = {"name": sub, "kind": kind, "root_path": str(library / sub), "profile": "storage_saver",
            "min_savings_pct": 10, **lib}
    r = client.post("/api/libraries", json=body)
    assert r.status_code == 201, r.text
    lib_id = r.json()["id"]
    app.state.scanner.scan(lib_id)
    return app, client, lib_id


def _run_next(app):
    pool = app.state.pool
    job = jobs.claim_next(app.state.db, "cpu", lambda j: True)
    assert job
    pool.run_job(job)
    return app.state.db.one("SELECT * FROM jobs WHERE id=?", (job["id"],))


def _media(client, title):
    items = client.get("/api/media", params={"q": title}).json()["items"]
    assert items, title
    return items[0]


def test_scan_analysis(app_env, library):
    app, client, lib_id = _setup(app_env, library)
    items = {m["title"]: m for m in client.get("/api/media", params={"library_id": lib_id}).json()["items"]}
    assert set(items) == {"Test Movie", "Big Buck Test", "HDR Sample", "Broken"}  # .part ignored
    tm = items["Test Movie"]
    assert (tm["video_codec"], tm["resolution"], tm["audio_count"], tm["subtitle_count"], tm["chapter_count"]) == \
        ("h264", "720p", 2, 1, 2)
    assert tm["status"] == "eligible" and tm["est_size_bytes"] < tm["size_bytes"]
    assert items["HDR Sample"]["hdr"] == "HDR10" and items["HDR Sample"]["bit_depth"] == 10
    assert items["Broken"]["status"] == "needs_review" and items["Broken"]["probe_error"]
    # second scan uses the cache
    st = app.state.scanner.scan(lib_id)
    assert st.cached == 4 and st.probed == 0


def test_manual_approval_flow(app_env, library):
    app, client, lib_id = _setup(app_env, library)
    m = _media(client, "Test Movie")
    original_bytes = Path(m["path"]).read_bytes()
    assert client.post("/api/queue", json={"media_ids": [m["id"]]}).json()["added"]
    # duplicate prevented
    assert client.post("/api/queue", json={"media_ids": [m["id"]]}).json()["skipped"]
    job = _run_next(app)
    assert job["status"] == "review_required", job["message"] + job["log"][-2000:]
    assert Path(m["path"]).read_bytes() == original_bytes  # untouched until approved
    assert "PASS audio tracks kept" in job["log"] and "PASS chapters kept" in job["log"]

    assert client.put("/api/settings/keep_originals", json={"value": "yes"}).status_code == 400
    assert client.put("/api/settings/keep_originals", json={"value": True}).status_code == 200
    r = client.post(f"/api/jobs/{job['id']}/approve")
    assert r.status_code == 200, r.text
    final = Path(r.json()["final"])
    assert final.exists() and final.stat().st_size < len(original_bytes)
    assert Path(r.json()["recovery_copy"]).read_bytes() == original_bytes
    after = client.get(f"/api/media/{m['id']}").json()
    assert after["video_codec"] == "hevc" and after["optimized_profile"] == "storage_saver"
    assert after["audio_count"] == 2 and after["subtitle_count"] == 1
    stats = client.get("/api/stats").json()
    assert stats["actual_recovered_bytes"] == 0
    assert stats["compression_savings_bytes"] == len(original_bytes) - final.stat().st_size
    assert stats["completed_jobs"] == 1


def test_dry_run_never_touches_media(app_env, library):
    app, client, lib_id = _setup(app_env, library, protection_mode="dry_run")
    m = _media(client, "Big Buck Test")
    before = os.stat(m["path"])
    client.post("/api/queue", json={"media_ids": [m["id"]]})
    job = _run_next(app)
    assert job["status"] == "completed" and job["message"].startswith("dry run")
    after = os.stat(m["path"])
    assert (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns)


def test_auto_replace_hdr_preserved(app_env, library):
    app, client, lib_id = _setup(app_env, library, protection_mode="auto_replace", min_savings_pct=1)
    client.patch(f"/api/libraries/{lib_id}", json={"profile": "uhd_hdr"})
    m = _media(client, "HDR Sample")
    client.post("/api/queue", json={"media_ids": [m["id"]], "profile": "uhd_hdr"})
    job = _run_next(app)
    # Either replaced with HDR intact, or held for review; never replaced with HDR lost.
    assert "FAIL HDR preserved" not in job["log"], job["log"][-1500:]
    if job["status"] == "completed":
        assert client.get(f"/api/media/{m['id']}").json()["hdr"] == "HDR10"


@pytest.mark.parametrize("mode", ["manual_approval", "auto_replace", "auto_recovery"])
def test_below_old_limit_preserves_both_for_approval(app_env, library, mode):
    app, client, lib_id = _setup(app_env, library, protection_mode=mode)
    client.patch(f"/api/libraries/{lib_id}", json={"min_savings_pct": 99.9})
    m = _media(client, "Big Buck Test")
    before = Path(m["path"]).read_bytes()
    jobs.enqueue(app.state.db, [m["id"]])
    job = _run_next(app)
    assert job["status"] == "review_required" and job["verified_sha256"]
    assert Path(m["path"]).read_bytes() == before
    assert Path(job["output_path"]).stat().st_size == job["output_size"]
    if mode != "manual_approval":
        assert "previous automatic replacement limit" in job["message"]


def test_source_modified_during_queue(app_env, library):
    app, client, lib_id = _setup(app_env, library, protection_mode="auto_replace")
    m = _media(client, "Big Buck Test")
    client.post("/api/queue", json={"media_ids": [m["id"]]})
    with open(m["path"], "ab") as f:
        f.write(b"\0")
    app2 = app
    job = jobs.claim_next(app2.state.db, "cpu", lambda j: True)
    with pytest.raises(RuntimeError, match="source changed"):
        app2.state.pool.run_job(job)


def test_tv_series_and_bulk_queue(app_env, library):
    app, client, lib_id = _setup(app_env, library, kind="tv", sub="TV")
    series = client.get("/api/tv/series").json()
    assert series[0]["series"] == "Test Show" and series[0]["episodes"] == 2
    r = client.post("/api/queue", json={"series": "Test Show", "season": 1}).json()
    assert len(r["added"]) == 2


def test_library_rejects_overlap_and_missing(app_env, library):
    app, client, lib_id = _setup(app_env, library)
    r = client.post("/api/libraries", json={"name": "x", "kind": "movies",
                                            "root_path": str(library / "Movies" / "Broken (2018)")})
    assert r.status_code == 409
    r = client.post("/api/libraries", json={"name": "y", "kind": "movies", "root_path": str(library / "nope")})
    assert r.status_code == 400


def _make_awkward_movie(root: Path) -> None:
    """5.1 and stereo audio, a comma in a title, an unnamed track, forced flags and black bars."""
    out = root / "Awkward Tracks (2023)" / "Awkward Tracks (2023).mkv"
    out.parent.mkdir(parents=True)
    srt = root.parent / "s.srt"
    srt.write_text("1\n00:00:00,500 --> 00:00:02,000\nHi\n", encoding="utf-8")
    args = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=24:duration=3",
            "-f", "lavfi", "-i", "sine=440:duration=3", "-i", str(srt),
            "-map", "0:v", "-map", "1:a", "-map", "1:a", "-map", "2:s", "-map", "2:s",
            "-vf", "drawbox=y=0:h=60:c=black:t=fill,drawbox=y=660:h=60:c=black:t=fill",
            "-c:v", "libx264", "-crf", "8", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "ac3", "-ac:a:0", "2", "-ac:a:1", "6", "-c:s", "srt",
            "-metadata:s:a:0", "language=rus", "-metadata:s:a:0", "title=Dub [License], v2",
            "-metadata:s:a:1", "language=eng",
            "-metadata:s:s:0", "language=fre", "-metadata:s:s:0", "title=Full, SDH",
            "-metadata:s:s:1", "language=ger",
            "-disposition:a:0", "default+forced", "-disposition:a:1", "0",
            "-disposition:s:0", "0", "-disposition:s:1", "forced", str(out)]
    subprocess.run(args, check=True, capture_output=True)


def test_track_names_kept_and_differences_warned(app_env, tmp_path):
    _make_awkward_movie(tmp_path / "media" / "Movies")
    app, client, lib_id = _setup(app_env, tmp_path / "media")
    m = _media(client, "Awkward Tracks")
    client.post("/api/queue", json={"media_ids": [m["id"]]})
    job = _run_next(app)
    assert job["status"] == "review_required", job["message"] + job["log"][-2000:]
    warnings = job["message"].partition("\nWarnings: ")[2]
    assert "picture cropped: 1280x720 -> 1280x600" in warnings
    assert "audio track 1 'forced' flag lost" in warnings
    assert "name changed" not in warnings

    info, _ = probe(job["output_path"])
    assert [(a.title, a.language, a.channels) for a in info.audio] == [
        ("Dub [License], v2", "rus", 2), (None, "eng", 6)]
    assert [s.title for s in info.subtitles] == ["Full, SDH", None]

    assert client.post(f"/api/jobs/{job['id']}/approve").status_code == 200
    final = app.state.db.one("SELECT message FROM jobs WHERE id=?", (job["id"],))["message"]
    assert final.startswith("replaced") and final.endswith(warnings)
