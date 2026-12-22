"""Asking before a conversion, other video formats, and converted files that wait beside their originals."""
import json
import os
import re
from pathlib import Path

import pytest
from conftest import HAVE_ENGINES
from test_e2e import _media, _run_next, _setup

from mediaopt import opener, profiles, rules, tracks
from mediaopt.engines.ffprobe import probe
from mediaopt.replace import ReplaceError, Replacer

needs_engines = pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
NV = ["nvenc_h265_10bit", "nvenc_h264"]


# ---- formats ---------------------------------------------------------------
def test_profile_in_another_format():
    base = profiles.get("maximum_quality")
    av1, h264 = profiles.get("maximum_quality@av1"), profiles.get("maximum_quality@h264")
    assert (av1["codec"], av1["cpu_encoder"], av1["name"]) == ("av1", "svt_av1_10bit", "Maximum Quality (AV1)")
    assert (h264["codec"], h264["cpu_encoder"], h264["bit_depth"]) == ("h264", "x264", 8)
    # Better than the usual quality of each format, as it is for H.265.
    for p in (av1, h264):
        usual = profiles.DEFAULT_QUALITY[p["codec"]]
        assert 0 < p["quality"] < usual["quality"] and 0 < p["hw_quality"] < usual["hw_quality"]
    assert av1["bpp"] < base["bpp"] < h264["bpp"]
    assert profiles.get("maximum_quality@hevc") == base
    for bad in ("maximum_quality@vp9", "nope@av1"):
        with pytest.raises(KeyError):
            profiles.get(bad)


def test_graphics_card_only_for_formats_that_passed_the_test():
    assert profiles.choose_encoder(profiles.get("balanced@h264"), "auto", NV, []) == ("nvenc_h264", "gpu")
    assert profiles.choose_encoder(profiles.get("balanced@av1"), "auto", NV, []) == ("svt_av1_10bit", "cpu")
    assert profiles.choose_encoder(profiles.get("balanced@av1"), "auto", [*NV, "nvenc_av1_10bit"], [])[1] == "gpu"


@pytest.mark.parametrize("hdr", ["HDR10", "HLG", "DV (HDR10)"])
def test_h264_never_takes_hdr(hdr):
    assert "HDR" in tracks.conflict(profiles.get("uhd_hdr@h264"), hdr, [])
    assert tracks.conflict(profiles.get("uhd_hdr@av1"), hdr, []) is None
    assert tracks.conflict(profiles.get("uhd_hdr@h264"), None, []) is None


def test_h264_is_not_expected_to_shrink_an_efficient_file():
    m = {"duration_s": 7200, "size_bytes": 25 * 10**8, "width": 1920, "height": 1080, "fps": 24, "video_codec": "hevc",
         "audio_codecs": "ac3"}
    assert rules.estimate_size(m, profiles.get("balanced@h264")) > m["size_bytes"]
    assert rules.estimate_size(m, profiles.get("balanced")) < m["size_bytes"]


# ---- asking first ----------------------------------------------------------
@needs_engines
def test_preview_says_what_would_happen_and_adds_nothing(app_env, library):
    app, client, _ = _setup(app_env, library)
    ids = [m["id"] for m in client.get("/api/media").json()["items"]]
    r = client.post("/api/queue/preview", json={"media_ids": ids, "profile": "balanced"}).json()
    assert len(r["ids"]) + len(r["little_ids"]) == 3 and r["blocked"] == [{"reason": "could not be read", "count": 1}]
    lib = r["libraries"][0]
    assert (lib["codec"], lib["uses"], lib["quality"], lib["protection_mode"]) == ("hevc", "cpu", 22, "manual_approval")
    assert Path(lib["example"]["converted"]).parent == Path(lib["example"]["original"]).parent
    assert lib["example"]["converted"].endswith(" - converted.mkv")
    assert client.get("/api/queue").json() == []
    r = client.post("/api/queue/preview", json={"media_ids": ids, "codec": "h264"}).json()
    assert any("H.264 would lose the HDR" in b["reason"] for b in r["blocked"])
    assert r["libraries"][0]["codec"] == "h264" and r["libraries"][0]["profile"] == "storage_saver"
    assert client.post("/api/queue/preview", json={"media_ids": ids, "profile": "nope"}).status_code == 400
    assert client.post("/api/queue/preview", json={"media_ids": ids, "codec": "vp9"}).status_code == 422


@needs_engines
def test_processor_or_graphics_card(app_env, library):
    app, client, _ = _setup(app_env, library)
    run = app.state.db.execute
    run("INSERT INTO settings(key, value) VALUES ('verified_hw_encoders', ?)", (json.dumps(NV),))
    m = _media(client, "Test Movie")

    def ask(**kw):
        r = client.post("/api/queue/preview", json={"media_ids": [m["id"]], "profile": "balanced", **kw}).json()
        lib = r["libraries"][0]
        return lib["encoder"], lib["quality"], lib["card_works"], r["seconds"]
    assert ask() == ask(hardware="gpu") == ("nvenc_h265_10bit", 26, True, None)
    assert ask(hardware="cpu") == ("x265_10bit", 22, True, None)
    assert ask(hardware="cpu", codec="h264")[0] == "x264" and ask(hardware="gpu", codec="h264")[0] == "nvenc_h264"
    assert ask(hardware="gpu", codec="av1")[::2] == ("svt_av1_10bit", False)  # did not pass the test: not offered
    assert client.post("/api/queue/preview", json={"media_ids": [1], "hardware": "magic"}).status_code == 422
    client.post("/api/queue", json={"media_ids": [m["id"]], "hardware": "cpu"})
    assert client.get("/api/queue").json()[0]["hardware"] == "cpu"
    # A finished conversion of a similar video gives a time.
    run("UPDATE media_files SET duration_s=7200, fps=24, size_bytes=50000000000, bitrate=NULL")
    run("UPDATE jobs SET status='completed', progress=100, fps=48, command=?",
               (json.dumps(["hb", "-e", "x265_10bit", "--encoder-preset", "medium"]),))
    run("UPDATE media_files SET status='eligible'")
    assert ask(hardware="cpu")[3] == 3600 and ask(hardware="gpu")[3] is None


def test_format_is_not_part_of_a_library(app_env, tmp_path):
    _, client = app_env
    (tmp_path / "m").mkdir()
    body = {"name": "x", "kind": "movies", "root_path": str(tmp_path / "m"), "profile": "balanced@av1"}
    assert client.post("/api/libraries", json=body).status_code == 400


@needs_engines
@pytest.mark.parametrize("codec", ["h264", "av1"])
def test_convert_to_another_format(app_env, library, codec):
    app, client, _ = _setup(app_env, library, min_savings_pct=0)
    m = _media(client, "Test Movie")
    assert client.post("/api/queue", json={"media_ids": [m["id"]], "codec": codec}).json()["added"]
    name = {"h264": "Storage Saver (H.264)", "av1": "Storage Saver (AV1)"}[codec]
    assert client.get("/api/queue").json()[0]["profile_name"] == name
    job = _run_next(app)
    assert job["status"] == "review_required", job["message"] + job["log"][-2000:]
    info, _ = probe(job["output_path"])
    assert info.video_codec == codec and info.converted[1] == name


# ---- waiting beside the original -------------------------------------------
def _waiting(app_env, library, title="Test Movie"):
    app, client, lib_id = _setup(app_env, library)
    m = _media(client, title)
    client.post("/api/queue", json={"media_ids": [m["id"]]})
    job = _run_next(app)
    assert job["status"] == "review_required", job["message"] + job["log"][-2000:]
    return app, client, lib_id, m, job, Path(job["output_path"])


@needs_engines
def test_waits_beside_the_original_without_becoming_media(app_env, library):
    app, client, lib_id, m, job, out = _waiting(app_env, library)
    src = Path(m["path"])
    assert out == src.with_name(f"{src.stem} - converted.mkv") and out.stat().st_size == job["output_size"]
    assert not list(app.state.pool.work_dir.glob("job-*"))
    before = client.get("/api/media").json()["total"]
    app.state.scanner.scan(lib_id)
    lib = app.state.db.one("SELECT * FROM libraries")
    assert app.state.scanner.scan_file(lib, str(out)) is None
    assert client.get("/api/media").json()["total"] == before
    assert client.get(f"/api/media/{m['id']}").json()["converted_copy"] == 0
    r = client.post(f"/api/jobs/{job['id']}/approve")
    assert r.status_code == 200, r.text
    assert not out.exists() and src.stat().st_size == job["output_size"]
    # The original is deleted, not kept, unless the setting says so.
    assert r.json()["recovery_copy"] is None and not list(library.rglob(".mediaopt-recovery"))
    assert "original deleted" in app.state.db.one("SELECT message FROM jobs WHERE id=?", (job["id"],))["message"]
    assert sorted(x.name for x in src.parent.iterdir() if "mediaopt-" in x.name) == []


@needs_engines
def test_reject_removes_only_the_converted_file(app_env, library):
    _, client, _, m, job, out = _waiting(app_env, library)
    before = Path(m["path"]).read_bytes()
    assert client.post(f"/api/jobs/{job['id']}/reject").status_code == 200
    assert not out.exists() and Path(m["path"]).read_bytes() == before


@needs_engines
def test_changed_result_is_not_put_in_place(app_env, library):
    app, client, _, m, job, out = _waiting(app_env, library)
    before = Path(m["path"]).read_bytes()
    app.state.pool._take_review(job["id"]).close()  # simulate losing the Windows write guard
    with open(out, "ab") as f:
        f.write(b"x")
    r = client.post(f"/api/jobs/{job['id']}/approve")
    assert r.status_code == 500 and "changed after it was checked" in r.text
    assert Path(m["path"]).read_bytes() == before and out.exists()


@needs_engines
def test_read_only_folder_keeps_the_result_in_the_working_folder(app_env, library, monkeypatch):
    from mediaopt import replace

    def refuse(*a):
        raise PermissionError("read only")
    monkeypatch.setattr(replace, "place_separate_output", refuse)
    app, client, _, _, job, out = _waiting(app_env, library)
    assert out.parent == app.state.pool.work_dir and "could not be saved next to the original" in job["message"]
    assert client.post(f"/api/jobs/{job['id']}/approve").status_code == 200


def test_failed_swap_gives_the_waiting_file_back(tmp_path, monkeypatch):
    orig, out = tmp_path / "a.mkv", tmp_path / "a - converted.mkv"
    orig.write_bytes(b"old" * 100)
    out.write_bytes(b"new")
    st = orig.stat()
    rep = Replacer(tmp_path / "journal")
    with pytest.raises(ReplaceError, match="changed"):
        rep.replace(1, str(orig), str(out), "auto_recovery", st.st_size + 1, st.st_mtime_ns)
    assert out.read_bytes() == b"new" and orig.read_bytes() == b"old" * 100
    real = os.replace

    def fail(a, b):
        if str(a).endswith("-staged"):
            raise OSError("share went away")
        real(a, b)
    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="went away"):
        rep.replace(1, str(orig), str(out), "auto_recovery", st.st_size, st.st_mtime_ns)
    assert out.read_bytes() == b"new" and orig.read_bytes() == b"old" * 100
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a - converted.mkv", "a.mkv", "journal"]


# ---- opening files ---------------------------------------------------------
def test_open_takes_jobs_not_paths(app_env, tmp_path, monkeypatch):
    app, client = app_env
    (tmp_path / "m").mkdir()
    film = tmp_path / "m" / "Film, part 1.mkv"
    film.write_bytes(b"x")
    client.post("/api/libraries", json={"name": "x", "kind": "movies", "root_path": str(tmp_path / "m")})
    db = app.state.db
    db.execute("INSERT INTO media_files(library_id, path, rel_path, size_bytes, mtime_ns) VALUES (1,?,?,1,1)",
               (str(film), film.name))
    db.execute("INSERT INTO jobs(media_id, profile, status, position, source_size, source_mtime_ns, output_path) "
               "VALUES (1,'balanced','review_required',1,1,1,?)", (str(tmp_path / "gone.mkv"),))
    ran = []
    monkeypatch.setattr(opener.subprocess, "Popen", ran.append)
    monkeypatch.setattr(opener, "available", lambda s: True)
    url = "/api/jobs/1/open"
    assert client.post(url, json={"file": "original", "how": "folder"}).status_code == 200
    assert client.post(url, json={"file": "original", "how": "player"}).status_code == 200
    explorer = os.path.join(os.environ.get("SystemRoot", "C:/Windows"), "explorer.exe")
    assert ran == [f'"{explorer}" /select,"{film}"', f'"{explorer}" "{film}"']
    assert client.post(url, json={"file": "converted", "how": "folder"}).status_code == 404
    assert client.post("/api/jobs/9/open", json={"file": "original", "how": "folder"}).status_code == 404
    assert client.post(url, json={"file": "C:/Windows/notepad.exe", "how": "player"}).status_code == 422
    with pytest.raises(ValueError):
        opener.show(r"C:\Windows\notepad.exe", play=True)
    monkeypatch.setattr(opener, "available", lambda s: False)
    assert client.post(url, json={"file": "original", "how": "folder"}).status_code == 409
    assert len(ran) == 2


def test_opener_picks_explorer_or_player_window():
    existing = [
        (10, "Chrome_WidgetWin_1", "Media Optimizer - Google Chrome", True),
        (20, "CabinetWClass", "Downloads - File Explorer", True),
        (30, "CabinetWClass", "Twelve Monkeys (1995) - File Explorer", False),
    ]
    before = {10, 20}
    # Prefers a brand-new visible Explorer window.
    assert opener._find_target_window(
        [*existing, (40, "CabinetWClass", "Movies - File Explorer", True)], before, "Twelve Monkeys (1995)", False
    ) == 40
    # Falls back to an existing/minimized Explorer window matching the folder name.
    assert opener._find_target_window(existing, before, "Twelve Monkeys (1995)", False) == 30
    # For Play, picks the new visible non-shell window and ignores Chrome/Explorer.
    assert opener._find_target_window(
        [*existing, (50, "Shell_TrayWnd", "Taskbar", True), (60, "vlc", "Movie.mkv - VLC", True)],
        before, "Twelve Monkeys (1995)", True
    ) == 60
    assert opener._find_target_window(existing, before, "Twelve Monkeys (1995)", True) is None


# ---- why a video is left out -------------------------------------------------
def test_every_reason_has_a_kind():
    media = {"size_bytes": 30 * 2**30, "duration_s": 7200, "width": 3840, "height": 2160, "fps": 24,
             "video_codec": "hevc", "audio_codecs": "ac3", "path": "a.mkv"}
    lib = {"min_size_bytes": 0, "min_savings_pct": 20}

    def kind(change=None, profile="balanced", **library):
        return rules.evaluate({**media, **(change or {})}, {**lib, **library}, profiles.get(profile)).kind
    assert kind({"hdr": "DV+HDR10"}) == ""  # it is kept
    assert kind({"hdr": "DV+HDR10"}, "balanced@av1") == "dolby_vision"
    assert kind({"probe_error": "bad"}) == kind({"duration_s": None}) == "unreadable"
    assert kind({"hdr": "HDR10"}, "balanced@h264") == "profile"
    assert kind(profile="original") == "no_convert"
    assert kind({"converted_at": "2026-12-15"}) == kind({"optimized_profile": "balanced"}) == "converted"
    assert kind(min_size_bytes=2**40) == "small_file"
    assert kind({"size_bytes": 3 * 2**30}) == ""
    assert kind({"size_bytes": 3 * 2**30, "bitrate": 40_000_000}) == "small_gain"


def test_every_kind_is_explained_on_the_pages():
    root = Path(__file__).parents[2]
    page = (root / "frontend/src/components/statusLabels.ts").read_text(encoding="utf-8")
    code = (root / "backend/mediaopt/rules.py").read_text(encoding="utf-8")
    kinds = set(re.findall(r'kind="(\w+)"|est, "(\w+)"', code))
    names = {a or b for a, b in kinds}
    assert len(names) == 7
    for k in [*names, "rejected"]:
        assert f"  {k}: {{ label:" in page


@needs_engines
def test_lists_say_why(app_env, library):
    app, client, _ = _setup(app_env, library)
    run = app.state.db.execute

    def reasons():
        return {m["title"]: m["reason"] and m["reason"]["kind"] for m in client.get("/api/media").json()["items"]}
    assert "unreadable" in reasons().values()
    m = _media(client, "Test Movie")
    run("UPDATE media_files SET hdr='DV+HDR10', status='needs_review' WHERE id=?", (m["id"],))
    assert reasons()[m["title"]] == "dolby_vision"
    assert client.get("/api/batch").json()["left_out"]["dolby_vision"] == 1
    run("UPDATE media_files SET hdr=NULL, status='skipped' WHERE id=?", (m["id"],))  # as after Reject
    assert reasons()[m["title"]] == "rejected"
    run("UPDATE media_files SET status='eligible' WHERE id=?", (m["id"],))
    assert reasons()[m["title"]] is None


@needs_engines
def test_media_counts_and_system_status_counts(app_env, library):
    app, client, _ = _setup(app_env, library)
    run = app.state.db.execute
    m = _media(client, "Test Movie")
    run("UPDATE media_files SET hdr='DV+HDR10', status='needs_review' WHERE id=?", (m["id"],))

    res = client.get("/api/media").json()
    assert res["counts"]["all"] == res["total"]
    assert res["counts"]["dolby_vision"] == 1
    assert res["counts"]["needs_review"] >= 1

    dv = client.get("/api/media", params={"status": "dolby_vision"}).json()
    assert dv["total"] == 1
    assert dv["items"][0]["id"] == m["id"]
    assert dv["counts"]["all"] == res["counts"]["all"]

    sys_status = client.get("/api/system/status").json()
    assert sys_status["counts"] == {"queue": 0, "review": 0, "subtitles": 0}


# ---- editing a library --------------------------------------------------------
def test_edited_library_settings_are_checked(app_env, tmp_path):
    _, client = app_env
    for d in ("m", "n"):
        (tmp_path / d).mkdir()
        lib = client.post("/api/libraries", json={"name": d, "kind": "movies", "root_path": str(tmp_path / d)}).json()
    url = f"/api/libraries/{lib['id']}"
    bad = [{"hardware": "magic"}, {"min_savings_pct": 120}, {"min_size_bytes": -1}, {"name": " "}]
    for key in ("recovery_path", "temp_path"):
        # a relative path, a library itself, another library, and a folder around them
        bad += [{key: x} for x in ("kept", "..", str(tmp_path / "m"), str(tmp_path / "n"), str(tmp_path))]
    before = client.get("/api/libraries").json()
    for body in bad:
        assert client.patch(url, json=body).status_code in (400, 422), body
    assert client.post("/api/libraries", json={"name": "x", "kind": "movies", "root_path": str(tmp_path / "m"),
                                               "recovery_path": "kept"}).status_code in (400, 409)
    assert [x["recovery_path"] for x in client.get("/api/libraries").json()] == [x["recovery_path"] for x in before]
    for good in (str(tmp_path / "kept"), str(tmp_path / "n" / ".kept"), ""):
        assert client.patch(url, json={"recovery_path": good}).json()["recovery_path"] == good


@needs_engines
def test_queue_filter_matches_its_count(app_env, library):
    app, client, _ = _setup(app_env, library)
    m = _media(client, "Test Movie")
    for status in ("queued", "converting", "verifying"):
        app.state.db.execute("UPDATE media_files SET status=? WHERE id=?", (status, m["id"]))
        r = client.get("/api/media", params={"status": "queued"}).json()
        assert r["total"] == r["counts"]["queued"] == 1
