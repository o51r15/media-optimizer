"""Custom profiles, track choices, decoding and HandBrake preset import."""
import json
import subprocess
import time
from pathlib import Path

import pytest
from conftest import HAVE_ENGINES
from test_mediaservers import _media, _setup

from mediaopt import custom_profiles, profiles, rules, tracks
from mediaopt.custom_profiles import ProfileIn
from mediaopt.engines import handbrake
from mediaopt.engines.ffprobe import AudioTrack, MediaInfo, SubtitleTrack, probe

NV = ["nvenc_h265", "nvenc_h265_10bit", "nvenc_av1_10bit"]
FASTER = {"nvdec": {"cpu_fps": 63, "gpu_fps": 134}}


def _prof(**kw):
    return custom_profiles.build(ProfileIn(**{"name": "x", **kw}))


def _info(**kw):
    return MediaInfo(
        audio=[AudioTrack("truehd", None, 8, "eng", True), AudioTrack("dts", "DTS-HD MA", 6, "fre", False),
               AudioTrack("dts", "DTS", 6, "eng", False), AudioTrack("ac3", None, 2, "ger", False),
               AudioTrack("ac3", None, 2, None, False)],
        subtitles=[SubtitleTrack("subrip", "eng", False, False), SubtitleTrack("hdmv_pgs_subtitle", "fra", False,
                                                                                         False),
                   SubtitleTrack("subrip", "und", False, False)], **kw)


def _arg(cmd, name):
    return cmd[cmd.index(name) + 1]


# ---- checking --------------------------------------------------------------
@pytest.mark.parametrize("bad, words", [
    ({"codec": "h264"}, "10-bit H.264"),
    ({"bit_depth": 8}, "HDR needs 10-bit"),
    ({"quality": 55}, "at most 51"),
    ({"encoder": "nvenc_av1_10bit"}, "cannot make this format"),
    ({"encoder": "nvenc_h265"}, "cannot make this format"),
    ({"max_height": 999}, "maximum height"),
    ({"audio_languages": ["klingon?"]}, "unknown language"),
    ({"name": "   "}, "name"),
    ({"preset_file": "C:/x.json"}, "preset_file"),
])
def test_bad_combinations_are_refused(app_env, bad, words):
    _, client = app_env
    r = client.post("/api/profiles", json={"name": "x", **bad})
    assert r.status_code == 422 and words in r.text


def test_create_edit_delete(app_env):
    _, client = app_env
    p = client.post("/api/profiles", json={"name": "  My  films ", "audio_languages": ["en", "fre"]}).json()
    assert (p["key"], p["name"], p["builtin"], p["audio_languages"]) == ("custom_1", "My films", False, ["eng", "fra"])
    assert client.post("/api/profiles", json={"name": "my films"}).status_code == 400
    assert client.post("/api/profiles", json={"name": "BALANCED"}).status_code == 400
    assert client.put("/api/profiles/balanced", json={"name": "y"}).json()["detail"].startswith("built-in")
    assert client.put("/api/profiles/custom_9", json={"name": "y"}).status_code == 404
    r = client.put("/api/profiles/custom_1", json={"name": "My films", "codec": "av1", "quality": 30})
    assert r.json()["cpu_encoder"] == "svt_av1_10bit"
    assert [x["key"] for x in client.get("/api/profiles").json()][-1] == "custom_1"
    assert client.delete("/api/profiles/balanced").status_code == 400
    assert client.delete("/api/profiles/custom_1").json() == {"ok": True}
    # A new profile never takes over the key of a deleted one, which files and old jobs may mention.
    assert client.post("/api/profiles", json={"name": "z"}).json()["key"] == "custom_2"


def test_profile_in_use(app_env, tmp_path):
    app, client = app_env
    (tmp_path / "m").mkdir()
    key = client.post("/api/profiles", json={"name": "mine"}).json()["key"]
    lib = client.post("/api/libraries", json={"name": "Films", "kind": "movies", "root_path": str(tmp_path / "m"),
                                              "profile": key}).json()
    assert client.get("/api/profiles").json()[-1]["used_by"] == ["Films"]
    assert "Films" in client.delete(f"/api/profiles/{key}").json()["detail"]
    assert client.patch(f"/api/libraries/{lib['id']}", json={"profile": "custom_77"}).status_code == 400
    db = app.state.db
    db.execute("INSERT INTO media_files(library_id, path, rel_path, size_bytes, mtime_ns, duration_s, bitrate, width, "
               "height, video_codec, audio_codecs, probe_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
               (lib["id"], "x", "x", 3 * 10**9, 1, 7200, 3_333_333, 1920, 1080, "h264", "ac3", "{}"))
    client.put(f"/api/profiles/{key}", json={"name": "mine", "min_savings_pct": 90})
    assert db.one("SELECT status FROM media_files")["status"] == "eligible"  # no hidden profile cutoff
    client.put(f"/api/profiles/{key}", json={"name": "mine", "min_savings_pct": 1})
    assert db.one("SELECT status FROM media_files")["status"] == "eligible"
    client.post("/api/queue", json={"media_ids": [1]})
    assert client.get("/api/queue").json()[0]["profile_name"] == "mine"
    client.patch(f"/api/libraries/{lib['id']}", json={"profile": "balanced"})
    assert "queue" in client.delete(f"/api/profiles/{key}").json()["detail"]
    client.post("/api/jobs/1/cancel")
    assert client.delete(f"/api/profiles/{key}").status_code == 200
    assert client.get("/api/history").json()[0]["profile_name"] == "deleted profile"
    r = client.post("/api/jobs/1/retry")
    assert r.status_code in (400, 409) and "deleted" in r.json()["detail"]


# ---- tracks ----------------------------------------------------------------
def test_builtin_command_is_unchanged():
    cmd = handbrake.build_command("hb", "i", "o", profiles.get("balanced"), "x265_10bit", _info())
    assert "--all-audio" in cmd and "--all-subtitles" in cmd and _arg(cmd, "--aencoder") == "copy"
    assert "--enable-hw-decoding" not in cmd and "--audio" not in cmd


def test_tracks_are_chosen_and_converted():
    p = _prof(audio="convert_lossless", audio_languages=["fra", "eng"], subtitle_languages=["eng"], audio_bitrate=448)
    cmd = handbrake.build_command("hb", "i", "o", p, "x265_10bit", _info())
    assert _arg(cmd, "--audio") == "1,2,3,5"  # an untagged track could be anything, so it stays
    assert _arg(cmd, "--aencoder") == "eac3,eac3,copy,copy"
    assert _arg(cmd, "--ab") == "448,448,448,256"
    assert _arg(cmd, "--subtitle") == "1,3"
    want = tracks.expected(p, _info())
    assert [(a.language, a.channels) for a in want.audio] == [("eng", 6), ("fre", 6), ("eng", 6), (None, 2)]
    assert [s.language for s in want.subtitles] == ["eng", "und"]


def test_never_a_silent_film():
    info = MediaInfo(audio=[AudioTrack("ac3", None, 6, "jpn", True)])
    assert [c.index for c in tracks.choose_audio(_prof(audio_languages=["eng"]), info.audio)] == [0]


def test_mp4_and_hdr_conflicts():
    info = _info()
    assert "picture subtitles" in tracks.conflict(_prof(container="av_mp4"), None, info.subtitles)
    assert tracks.conflict(_prof(container="av_mp4", subtitle_languages=["eng"]), None, info.subtitles) is None
    skip = _prof(bit_depth=8, hdr="skip")
    assert "HDR" in tracks.conflict(skip, "HDR10", []) and tracks.conflict(skip, None, []) is None
    assert tracks.conflict(_prof(), "HDR10", info.subtitles) is None
    assert tracks.conflict(profiles.get("balanced"), "HDR10", info.subtitles) is None


def test_estimate_follows_the_profile():
    media = {"size_bytes": 27 * 10**9, "duration_s": 7200, "bitrate": 30_000_000, "width": 1920, "height": 1080,
             "fps": 24, "video_codec": "h264", "probe_json": json.dumps(_info().to_dict())}

    def size(**kw):
        return rules.estimate_size(media, _prof(**kw))
    assert size(quality=18) > size(quality=22) > size(quality=28)
    assert size(max_height=720) < size()
    assert size(audio="convert_lossless") < size() and size(audio_languages=["ger"]) < size()
    assert size(codec="h264", bit_depth=8, hdr="skip", quality=20) > size()
    assert _prof()["bpp"] == profiles.get("balanced")["bpp"]


# ---- encoder and decoder ---------------------------------------------------
def test_encoder_choice():
    avail = ["x265_10bit", "svt_av1_10bit", "x265", *NV]
    def pick(hardware="auto", verified=NV, **kw):
        return profiles.choose_encoder(_prof(**kw), hardware, verified, avail)
    assert pick() == ("nvenc_h265_10bit", "gpu")
    assert pick(encoder="cpu") == ("x265_10bit", "cpu")
    assert pick(encoder="nvenc_h265_10bit", verified=[]) == ("x265_10bit", "cpu")
    assert pick(codec="av1", encoder="nvenc_av1_10bit") == ("nvenc_av1_10bit", "gpu")
    assert pick(bit_depth=8, hdr="skip") == ("nvenc_h265", "gpu")
    assert pick(hardware="cpu", encoder="nvenc_h265_10bit") == ("x265_10bit", "cpu")


def test_decoder_choice():
    def pick(enc="nvenc_h265_10bit", speeds=FASTER, hdr=None, verified=NV, **kw):
        return handbrake.choose_decoder(_prof(**kw), enc, verified, speeds, hdr)
    assert pick() == "nvdec" and pick(hdr="HDR10") == "nvdec"
    assert pick(speeds={}) is None  # not timed here yet
    assert pick(speeds={"nvdec": {"cpu_fps": 100, "gpu_fps": 110}}) is None
    assert pick(enc="x265_10bit") is None and pick(hdr="HDR10+") == "nvdec"
    qsv = {"enc": "qsv_h265_10bit", "verified": ["qsv_h265_10bit"], "speeds": {"qsv": FASTER["nvdec"]}}
    assert pick(**qsv) == "qsv" and pick(**qsv, hdr="DV+HDR10") is None  # only tested with NVDEC
    assert pick(decoding="cpu") is None
    assert pick(decoding="gpu", enc="x265_10bit", speeds={}) == "nvdec"
    assert pick(decoding="gpu", enc="x265_10bit", verified=[]) is None
    cmd = handbrake.build_command("hb", "i", "o", _prof(), "nvenc_h265_10bit", None, "nvdec")
    assert _arg(cmd, "--enable-hw-decoding") == "nvdec"


def test_decoding_is_timed(tmp_path, monkeypatch):
    logs = [b"average encoding speed for job is 60.5 fps", b"average encoding speed for job is 0.000000 fps"]
    monkeypatch.setattr(handbrake.subprocess, "run",
                        lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, b"", logs.pop(0)))
    s = handbrake.measure_decoding("hb", "nvenc_h265_10bit", "nvdec", "x", 960, tmp_path)
    assert s["cpu_fps"] == 60.5 and s["gpu_fps"] > 60.5  # 0 means "too quick to tell"


def test_preview(app_env):
    app, client = app_env
    app.state.db.execute("INSERT INTO settings(key, value) VALUES ('verified_hw_encoders', ?), ('hw_decoding', ?)",
                         (json.dumps(NV), json.dumps(FASTER)))
    r = client.post("/api/profiles/preview", json={"name": "x", "audio": "convert_lossless"}).json()
    assert r["encoder"] == "nvenc_h265_10bit" and r["decodes_on"] == "gpu" and "--audio 1,2,3" in r["command"]
    assert r["example"]["to"] < r["example"]["from"]
    r = client.post("/api/profiles/preview", json={"name": "x", "encoder": "qsv_h265_10bit"}).json()
    assert r["encoder"] != "qsv_h265_10bit" and "has not passed" in r["warnings"][0]
    assert client.get("/api/profiles").json()[-1]["builtin"]  # a preview saves nothing


# ---- HandBrake presets -----------------------------------------------------
PRESET = {"PresetName": "My TV", "VideoEncoder": "x265_10bit", "VideoQualityType": 2, "VideoQualitySlider": 24.0,
          "VideoPreset": "slow", "PictureHeight": 1080, "PictureCropMode": 0, "FileFormat": "av_mkv",
          "AudioList": [{"AudioEncoder": "av_aac"}], "AudioLanguageList": ["eng", "any"],
          "AudioTrackSelectionBehavior": "first", "SubtitleTrackSelectionBehavior": "none", "VideoFramerate": "30"}


def test_preset_import(app_env):
    _, client = app_env
    data = {"PresetList": [{"Folder": True, "PresetName": "Mine", "ChildrenArray": [
        PRESET, {**PRESET, "PresetName": "Fixed", "VideoQualityType": 1, "VideoEncoder": "nvenc_h264"}]}]}
    first, second = client.post("/api/profiles/import", json={"content": data}).json()
    p = first["profile"]
    assert (p["quality"], p["encoder_preset"], p["max_height"], p["crop_mode"]) == (24, "slow", 1080, "auto")
    assert p["audio_encoder"] == "av_aac" and p["audio_languages"] == ["eng"]
    assert any("frame rate" in n for n in first["notes"])
    assert second["profile"]["encoder"] == "nvenc_h264" and any("constant quality" in n for n in second["notes"])
    for x in (p, second["profile"]):  # what we hand out can be saved
        assert client.post("/api/profiles", json=x).status_code == 201, x
    for bad in ({}, {"PresetList": "x"}, {"PresetList": [5, {"ChildrenArray": [None]}]}):
        assert client.post("/api/profiles/import", json={"content": bad}).status_code == 400


@pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
@pytest.mark.parametrize("name", ["H.265 MKV 1080p30", "Fast 1080p30", "AV1 MKV 2160p60 4K", "H.265 NVENC 2160p 4K"])
def test_real_handbrake_presets_import(tmp_path, name):
    out = tmp_path / "p.json"
    subprocess.run(["HandBrakeCLI", "--preset", name, "--preset-export", "Mine", "--preset-export-file", str(out)],
                   capture_output=True, timeout=60)
    if not out.exists():
        pytest.skip("this HandBrake has no such preset")
    [r] = custom_profiles.read_presets(json.loads(out.read_text(encoding="utf-8")))
    ProfileIn(**r["profile"])


# ---- real conversions ------------------------------------------------------
def _convert(app, client, title, profile):
    pool, m = app.state.pool, _media(client, title)
    client.post("/api/queue", json={"media_ids": [m["id"]], "profile": profile})
    pool._running = True
    pool.apply_worker_counts()
    end = time.time() + 90
    job = client.get("/api/queue").json()[0]["id"]
    while client.get(f"/api/jobs/{job}").json()["status"] in ("queued", "preparing", "converting", "verifying") \
            and time.time() < end:
        time.sleep(0.2)
    return client.get(f"/api/jobs/{job}").json()


@pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
@pytest.mark.parametrize("settings", [
    {"audio_languages": ["eng"], "subtitle_languages": ["fra"], "encoder_preset": "veryfast"},
    {"codec": "av1", "quality": 45, "encoder_preset": "veryfast", "max_height": 480},
    {"codec": "h264", "bit_depth": 8, "hdr": "skip", "container": "av_mp4", "encoder_preset": "veryfast"},
])
def test_convert_with_a_custom_profile(app_env, library, settings):
    app, client, _ = _setup(app_env, library)
    key = client.post("/api/profiles", json={"name": "c", "encoder": "cpu", **settings}).json()["key"]
    j = _convert(app, client, "Test Movie", key)
    assert j["status"] == "review_required", j["message"] + (j["log"] or "")
    out, _ = probe(j["output_path"])
    assert out.video_codec == settings.get("codec", "hevc")
    assert Path(j["output_path"]).suffix == (".mp4" if "container" in settings else ".mkv")
    if "audio_languages" in settings:
        assert len(out.audio) == 1 and not out.subtitles
    if "max_height" in settings:
        assert out.height <= 480


@pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
def test_failed_graphics_decoding_falls_back(app_env, library, monkeypatch):
    app, client, _ = _setup(app_env, library)
    key = client.post("/api/profiles", json={"name": "c", "encoder": "cpu", "decoding": "gpu",
                                             "encoder_preset": "veryfast"}).json()["key"]
    monkeypatch.setattr(handbrake, "choose_decoder", lambda *a: "nvdec")
    pool, real, seen = app.state.pool, app.state.pool._encode, []

    def encode(jid, cmd, log):
        seen.append("--enable-hw-decoding" in cmd)
        if seen[-1]:
            raise RuntimeError("no card")
        real(jid, cmd, log)
    monkeypatch.setattr(pool, "_encode", encode)
    j = _convert(app, client, "Test Movie", key)
    assert j["status"] == "review_required" and seen == [True, False] and "trying again" in j["log"]


@pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
def test_hdr_is_refused_before_encoding(app_env, library):
    app, client, _ = _setup(app_env, library)
    key = client.post("/api/profiles", json={"name": "c", "bit_depth": 8, "hdr": "skip"}).json()["key"]
    j = _convert(app, client, "HDR Sample", key)
    assert j["status"] == "failed" and "leaves HDR videos alone" in j["message"] and not j["output_path"]
