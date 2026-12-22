"""Keeping only the subtitles in the user's languages, and checking only those."""
import json
import os
import subprocess
import sys
import threading
import time

import pytest
from conftest import HAVE_ENGINES
from test_e2e import _media, _run_next, _setup

from mediaopt import subtitles, subtracks, tracks
from mediaopt.engines import subsync
from mediaopt.engines.ffprobe import AudioTrack, MediaInfo, SubtitleTrack, parse_probe, probe

needs_engines = pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
LANGS = ["eng", "fra", "deu", "spa", "ita", "nld", "pol", "rus"]


def _t(language, forced=False, codec="subrip", title=None):
    return SubtitleTrack(codec, language, default=False, forced=forced, title=title)


def _decide(found, added=(), languages=("eng",), profile=None):
    return tracks.decide_subtitles(profile or {}, found, {"mode": "languages", "languages": list(languages)}, added)


def test_keeps_my_languages_forced_and_untagged():
    found = [_t("eng"), _t("fra"), _t("fra", True), _t("eng", codec="hdmv_pgs_subtitle"), _t(None), _t("ger"),
             _t("spa", title="Forced")]
    assert _decide(found) == ([0, 2, 3, 4, 6], [])
    assert _decide(found, languages=("eng", "deu"))[0] == [0, 2, 3, 4, 5, 6]


def test_a_file_without_my_languages_keeps_everything():
    found = [_t("fra"), _t("deu"), _t("eng", True)]
    assert _decide(found) == ([0, 1, 2], [0, 1])
    assert _decide(found, added=["fra"]) == ([0, 1, 2], [0, 1])
    assert _decide(found, added=["eng"]) == ([2], [])  # a new English one goes in
    assert _decide([]) == ([], [])


def test_related_codes_count_as_the_same_language():
    assert _decide([_t("nob"), _t("fra")], languages=("nor",))[0] == [0]
    assert _decide([_t("chi"), _t("fra")], languages=("zho",))[0] == [0]


def test_profile_limits_still_apply():
    found = [_t("eng"), _t("fra"), _t("deu")]
    assert _decide(found, languages=("eng", "fra"), profile={"subtitle_languages": ["fra", "deu"]})[0] == [1]


def test_which_choice_applies():
    def mode(choice, library, count):
        return tracks.subtitle_choice(choice, library, ["eng"], count)["mode"]
    auto = {"mode": "auto"}
    assert [mode(auto, "keep", n) for n in (6, 7)] == ["keep", "languages"]
    assert mode(auto, "text", 40) == "text" and mode(None, "keep", 40) == "keep" and mode(None, "languages", 1) \
        == "languages"
    assert tracks.subtitle_choice({"mode": "languages", "languages": ["fra"]}, "keep", ["eng"], 9)["languages"] \
        == ["fra"]


def test_only_kept_tracks_in_my_languages_are_compared(tmp_path):
    for name in ("a.mkv", "a.en.srt", "a.fr.srt", "a.srt"):
        (tmp_path / name).write_text("x")
    info = MediaInfo(subtitles=[_t(x, title="Full") for x in ("eng", "fra", "eng", None)])
    info.subtitles[2].title = "SDH"
    found = subtracks.find_sources(str(tmp_path / "a.mkv"), info, frozenset(), ["eng"], [0, 1, 3])
    assert [s.stream_index if s.path is None else os.path.basename(s.path) for s in found] \
        == [0, 3, "a.en.srt", "a.srt"]
    asked = frozenset({os.path.normcase(str(tmp_path / "a.fr.srt"))})
    found = subtracks.find_sources(str(tmp_path / "a.mkv"), info, asked, ["eng"], [])
    assert [os.path.basename(s.path) for s in found] == ["a.en.srt", "a.fr.srt", "a.srt"]


def test_settings_take_over_the_old_language(app_env, tmp_path):
    app, client = app_env
    assert client.get("/api/settings").json()["subtitle_languages"] == ["eng"]
    app.state.db.execute("INSERT INTO settings(key, value) VALUES ('subtitle_language', '\"fra\"')")
    assert subtitles.my_languages(app.state.db) == ["fra"]
    client.put("/api/settings/subtitle_languages", json={"value": ["eng", "deu"]})
    assert client.get("/api/settings").json()["subtitle_languages"] == ["eng", "deu"]
    lib = client.post("/api/libraries", json={"name": "a", "kind": "movies", "root_path": str(tmp_path),
                                             "subtitle_tracks": "languages"}).json()
    assert lib["subtitle_tracks"] == "languages" and lib["subtitle_languages"] == ["eng", "deu"]


def test_progress_lines_and_time_limit():
    script = "print('out_time_us=2500000');print('out_time_us=N/A');print('oh no')"
    seen = []
    out = subsync._run([sys.executable, "-c", script], 30, None, seen.append)
    assert seen == ["out_time_us=2500000", "out_time_us=N/A"] and out.strip() == "oh no"
    for on_line in (None, seen.append):
        with pytest.raises(subsync.SyncError, match="timed out"):
            subsync._run([sys.executable, "-c", "import time;time.sleep(30)"], 1, None, on_line)


@pytest.fixture
def many(app_env, library):
    """Two films: one with a late English track among eight languages, one with an English and a French track."""
    if not HAVE_ENGINES:
        pytest.skip("engines not installed")
    video = next((library / "Subtitles").glob("Embedded*/*.mkv"))
    late = next((library / "Subtitles").glob("Late*/*.mkv"))
    made = []
    for target, langs in ((video, LANGS), (late, ["eng", "fra"])):
        out = target.with_name("new.mkv")
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(video), "-i", str(target), "-map", "1:v", "-map", "1:a"]
        for n, lang in enumerate(langs):
            cmd += ["-map", "0:s:0", f"-metadata:s:s:{n}", f"language={lang}"]
        subprocess.run([*cmd, "-c", "copy", str(out)], check=True)
        made.append((out, target))
    for out, target in made:
        out.replace(target)
    for srt in late.parent.glob("*.srt"):
        srt.unlink()
    app, client, _ = _setup(app_env, library, sub="Subtitles", min_savings_pct=0)
    return app, client, _media(client, "Embedded Subs"), _media(client, "Late Subs")


def test_suggestion_is_per_film(many):
    app, client, big, small = many
    body = {"media_ids": [big["id"], small["id"]], "subtitle_tracks": "auto"}
    info = client.post("/api/queue/preview", json=body).json()["tracks"]
    assert (info["many"], info["other"], info["auto"], info["removed"], info["nothing_mine"]) == (1, 2, 1, 7, 0)
    assert (info["most"]["title"], info["most"]["tracks"], info["most"]["languages"]) == ("Embedded Subs", 8, 8)
    # For one video the page ticks what the app would keep by itself.
    one = next(m["id"] for m in client.get("/api/media?limit=100").json()["items"] if m["title"] == "Embedded Subs")
    for how in ("auto", "keep", "text", "languages"):
        t = client.post("/api/queue/preview", json={"media_ids": [one], "subtitle_tracks": how}).json()["tracks"]
        assert len(t["kept"]) == 8 - t["removed"] and (how != "keep" or t["kept"] == list(range(8))), how
        assert how != "languages" or t["kept"] == t["mine"]
    everywhere = client.post("/api/queue/preview", json={**body, "subtitle_tracks": "languages"}).json()["tracks"]
    assert everywhere["removed"] == 8
    client.post("/api/queue", json=body)
    stored = {r["media_id"]: r["subtitle_tracks"] for r in app.state.db.query("SELECT * FROM jobs")}
    assert json.loads(stored[big["id"]]) == {"languages": ["eng"], "mode": "languages"} and stored[small["id"]] is None


def test_converted_file_has_only_my_languages(many, monkeypatch):
    app, client, big, _ = many
    read, seen = [], []
    real, execute = subsync.extract, app.state.db.execute
    monkeypatch.setattr(subsync, "extract", lambda *a, **k: (read.append((len(a[2]), len(a[3]))), real(*a, **k))[1])

    def watch(sql, params=()):
        if sql.startswith("UPDATE jobs SET progress=?, eta_s=?") and app.state.pool.checking:
            seen.append(params)
        return execute(sql, params)
    monkeypatch.setattr(app.state.db, "execute", watch)
    client.post("/api/queue", json={"media_ids": [big["id"]], "subtitle_tracks": "languages"})
    job = _run_next(app)
    assert job["status"] == "review_required", job["message"]
    assert [(s.language, s.title) for s in probe(job["output_path"])[0].subtitles] == [("eng", None), ("eng", "Synced")]
    assert read == [(1, 1)]  # one sound track and one subtitle, not eight
    assert "Removed 7 text tracks, added Synced." in job["message"]
    assert [t for *_, t, _ in seen][0] == "reading the sound of the video"
    assert seen[-1][2] == "comparing subtitle 1 of 1" and seen[-1][0] == 90


def test_check_can_be_skipped(many, monkeypatch):
    app, client, big, _ = many
    pool = app.state.pool
    jid = client.post("/api/queue", json={"media_ids": [big["id"]], "subtitle_tracks": "languages"}).json()["added"][0]
    url = f"/api/jobs/{jid}/skip-subtitle-check"
    assert client.post(url).status_code == 409  # it only waits

    def endless(ffmpeg, video, wavs, subs, register, progress, check):
        progress(1)
        subsync._run([sys.executable, "-c", "import time;time.sleep(60)"], 60, register)
    monkeypatch.setattr(subsync, "extract", endless)
    replies = []

    def press():
        end = time.time() + 30
        while jid not in pool._procs and time.time() < end:
            time.sleep(0.05)
        row = client.get("/api/queue").json()[0]
        replies.append((row["checking"], row["checks_subtitles"], row["asks_first"], client.post(url).status_code))
    t = threading.Thread(target=press)
    t.start()
    start = time.time()
    job = _run_next(app)
    t.join()
    assert replies == [(True, 1, 1, 200)] and time.time() - start < 45
    assert job["status"] == "review_required", job["message"]
    assert "Subtitle check: You skipped it, so the subtitles were not compared" in job["message"]
    assert [s.language for s in probe(job["output_path"])[0].subtitles] == ["eng"]
    assert job["check_subtitles"] == 0 and not pool.checking and not pool._skip
    assert client.post(url).status_code == 409


def test_skipping_keeps_what_was_finished(tmp_path, app_env, monkeypatch):
    app, _ = app_env
    info = MediaInfo(duration_s=10, audio=[AudioTrack("ac3", None, 2, "eng", True)],
                     subtitles=[_t("eng"), _t("eng", title="SDH")])
    (tmp_path / "a.mkv").write_text("x")
    monkeypatch.setattr(subsync, "extract", lambda *a, **k: None)
    monkeypatch.setattr(subtracks, "find_executable", lambda *a: "ffmpeg")
    done = []

    def sync(*a):
        done.append(1)
    monkeypatch.setattr(subsync, "sync", sync)
    monkeypatch.setattr(subsync, "judge", lambda r: ("in_sync", "already in sync"))

    def check():
        if done:
            raise subtracks.Skipped()
    out = subtracks.prepare(app.state.pool, {"id": 1, "path": str(tmp_path / "a.mkv")},
                            {"add_synced_subtitles": 1, "download_subtitles": 0}, info, tmp_path / "t",
                            lambda p: None, check, ["eng"], [0, 1])
    assert [o.result for o in out] == ["in_sync", "skipped"]
    assert subtracks.summary(str(tmp_path / "a.mkv"), info, out) \
        == "The English text subtitle already matches the speech. You skipped the rest of the check."


def test_track_names_and_flags():
    """MP4 files keep the name in another field, and it is the only thing that tells such tracks apart."""
    found = parse_probe({"streams": [
        {"codec_type": "subtitle", "codec_name": "mov_text", "tags": {"language": "spa", "name": "LA FRC"}},
        {"codec_type": "subtitle", "codec_name": "subrip", "tags": {"title": "English"},
         "disposition": {"hearing_impaired": 1, "comment": 1}}]}).subtitles
    assert (found[0].title, found[0].hearing_impaired) == ("LA FRC", False)
    assert (found[1].title, found[1].hearing_impaired, found[1].commentary) == ("English", True, True)


def test_names_missed_by_an_older_scan_are_read_when_needed(app_env, tmp_path, monkeypatch):
    app, client = app_env
    old = [{"codec": "mov_text", "language": "spa", "forced": False, "default": False, "title": None}]
    lib = client.post("/api/libraries", json={"name": "a", "kind": "movies", "root_path": str(tmp_path)}).json()["id"]
    app.state.db.execute("INSERT INTO media_files(id, library_id, rel_path, path, size_bytes, mtime_ns, probe_json) "
                         "VALUES (1, ?, 'Old.mp4', 'Old.mp4', 1, 1, ?)",
                         (lib, json.dumps({"audio": [], "subtitles": old})))
    calls = []

    def probed(path, exe=None, timeout=0):
        calls.append(path)
        return MediaInfo(subtitles=[_t("spa", codec="mov_text", title="LA")]), {}
    monkeypatch.setattr("mediaopt.engines.ffprobe.probe", probed)
    for _ in range(2):
        assert client.get("/api/media/1").json()["probe"]["subtitles"][0]["title"] == "LA"
    assert len(calls) == 1  # saved, so only once
