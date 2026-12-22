"""NVIDIA 4K split-frame encoding and CUDA-accelerated verify tests."""
import io
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import HAVE_ENGINES

from mediaopt import jobs, profiles
from mediaopt.engines import dynamic_hdr, ffmpeg, find_executable, handbrake, verify
from mediaopt.engines.ffprobe import MediaInfo


def _measured(base_fps=50.0, split_fps=75.0, size_ratio=1.01):
    return {"nvenc_h265_10bit": {"base_fps": base_fps, "split_fps": split_fps, "size_ratio": size_ratio},
            "nvenc_av1_10bit": {"base_fps": base_fps, "split_fps": split_fps, "size_ratio": size_ratio}}


@pytest.mark.parametrize("enc,w,h,prof,measured,mode,workers,want", [
    ("nvenc_h265_10bit", 3840, 2160, {}, _measured(), "auto", 1, True),
    ("nvenc_h265_10bit", 3840, 1608, {}, _measured(), "auto", 1, True),
    ("nvenc_av1_10bit", 3840, 2160, {}, _measured(), "auto", 1, True),
    ("nvenc_h265_10bit", 3840, 2160, {}, _measured(), "off", 1, False),
    ("nvenc_h265_10bit", 3840, 2160, {}, _measured(), "auto", 2, False),
    ("nvenc_h265_10bit", 1920, 1080, {}, _measured(), "auto", 1, False),
    ("nvenc_h265_10bit", 3840, 2160, {"max_height": 1080}, _measured(), "auto", 1, False),
    ("nvenc_h265_10bit", 3840, 2160, {"max_width": 1920}, _measured(), "auto", 1, False),
    ("nvenc_h264", 3840, 2160, {}, _measured(), "auto", 1, False),
    ("x265_10bit", 3840, 2160, {}, _measured(), "auto", 1, False),
    ("nvenc_h265_10bit", 3840, 2160, {}, _measured(50.0, 54.0), "auto", 1, False),
    ("nvenc_h265_10bit", 3840, 2160, {}, _measured(50.0, 56.0), "auto", 1, True),
    ("nvenc_h265_10bit", 3840, 2160, {}, _measured(50.0, 75.0, 1.15), "auto", 1, False),
    ("nvenc_h265_10bit", 3840, 2160, {}, {}, "auto", 1, False),
])
def test_choose_split_encode(enc, w, h, prof, measured, mode, workers, want):
    info = MediaInfo(width=w, height=h)
    assert handbrake.choose_split_encode(enc, info, prof, measured, mode=mode, gpu_workers=workers) is want


def test_build_command_split_encode():
    base = handbrake.build_command("hb", "in.mkv", "out.mkv", {}, "nvenc_h265_10bit", split_encode=False)
    split = handbrake.build_command("hb", "in.mkv", "out.mkv", {}, "nvenc_h265_10bit", split_encode=True)
    assert "-x" not in base
    i = split.index("-x")
    assert split[i + 1] == "split_encode_mode=forced"


def test_measure_split_encode_parses_and_cleans_up(tmp_path, monkeypatch):
    seen = []

    def fake_run(cmd, **kw):
        out = Path(cmd[cmd.index("-o") + 1])
        is_split = "-x" in cmd
        seen.append(cmd)
        out.write_bytes(b"x" * (1020 if is_split else 1000))
        fps = 75.0 if is_split else 50.0
        return subprocess.CompletedProcess(cmd, 0, b"", f"average encoding speed for job is {fps} fps".encode())

    monkeypatch.setattr(handbrake.subprocess, "run", fake_run)
    res = handbrake.measure_split_encode("hb", "nvenc_h265_10bit", "sample.mkv", 240, tmp_path, decoder="nvdec")
    assert res == {"base_fps": 50.0, "split_fps": 75.0, "size_ratio": 1.02}
    assert "--enable-hw-decoding" in seen[0] and "-x" not in seen[0]
    assert "-x" in seen[1] and "split_encode_mode=forced" in seen[1]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("speeds,mode,want", [
    ({"cuda": {"cpu_fps": 100.0, "gpu_fps": 150.0}}, "auto", "cuda"),
    ({"cuda": {"cpu_fps": 100.0, "gpu_fps": 110.0}}, "auto", None),
    ({"cuda": {"cpu_fps": 100.0, "gpu_fps": 200.0}}, "off", None),
    ({}, "auto", None),
])
def test_choose_hw_verify(speeds, mode, want):
    assert verify.choose_hw_verify(speeds, mode) == want


class _FakeProc:
    def __init__(self, rc=0, err=b""):
        self.stdout = io.BytesIO(b"out_time_us=1000000\n")
        self.returncode = rc
        self._err = err

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def wait(self):
        return self.returncode

    def kill(self):
        self.returncode = -9


def test_decode_check_cuda_flags_and_cpu_fallback(monkeypatch):
    cmds = []

    def fake_popen(cmd, stdout=None, stderr=None):
        cmds.append(cmd)
        if "-hwaccel" in cmd:
            stderr.write(b"unsupported codec on cuda")
            return _FakeProc(rc=1)
        return _FakeProc(rc=0)

    monkeypatch.setattr(verify, "find_executable", lambda name, override=None: "ffmpeg")
    monkeypatch.setattr(verify.subprocess, "Popen", fake_popen)
    ok, detail = verify.decode_check("movie.mkv", "ffmpeg", hwaccel="cuda")
    assert ok and detail == ""
    assert len(cmds) == 2
    hi = cmds[0].index("-hwaccel")
    assert cmds[0][hi:hi + 4] == ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]
    assert hi < cmds[0].index("-i")
    assert "-hwaccel" not in cmds[1]


def test_decode_check_confirms_corruption_on_cpu(monkeypatch):
    def fake_popen(cmd, stdout=None, stderr=None):
        stderr.write(b"corrupt frame")
        return _FakeProc(rc=1)

    monkeypatch.setattr(verify, "find_executable", lambda name, override=None: "ffmpeg")
    monkeypatch.setattr(verify.subprocess, "Popen", fake_popen)
    ok, detail = verify.decode_check("bad.mkv", "ffmpeg", hwaccel="cuda")
    assert not ok and "corrupt frame" in detail


def test_decode_check_no_fallback_on_timeout(monkeypatch):
    import time
    calls = []

    class _SlowProc(_FakeProc):
        def __init__(self):
            super().__init__(rc=0)
            self.stdout = self

        def __iter__(self):
            time.sleep(0.05)
            yield b"out_time_us=1000000\n"

    def fake_popen(cmd, stdout=None, stderr=None):
        calls.append(cmd)
        return _SlowProc()

    monkeypatch.setattr(verify, "find_executable", lambda name, override=None: "ffmpeg")
    monkeypatch.setattr(verify.subprocess, "Popen", fake_popen)
    ok, detail = verify.decode_check("movie.mkv", "ffmpeg", timeout=0, hwaccel="cuda")
    assert not ok and detail == "decode check timed out" and len(calls) == 1


def test_hw_settings_api(app_env):
    _, client = app_env
    for key in ("split_encode", "gpu_verify"):
        for val in ("auto", "off"):
            assert client.put(f"/api/settings/{key}", json={"value": val}).status_code == 200
            assert client.get("/api/settings").json()[key] == val
        for bad in ("on", True, None, 1, ["auto"]):
            assert client.put(f"/api/settings/{key}", json={"value": bad}).status_code == 400
        assert client.get("/api/settings").json()[key] == "off"


def test_worker_falls_back_when_split_frame_fails(app_env, tmp_path, monkeypatch):
    app, _ = app_env
    db, pool = app.state.db, app.state.pool
    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()
    src = lib_dir / "Movie.mkv"
    src.write_bytes(b"source-data")
    st = src.stat()
    lid = db.execute("INSERT INTO libraries(name,kind,root_path,protection_mode) VALUES ('L','movies',?,'dry_run')",
                     (str(lib_dir),)).lastrowid
    mid = db.execute("INSERT INTO media_files(library_id,path,rel_path,size_bytes,mtime_ns,status) "
                     "VALUES (?,?,?, ?,?,'eligible')",
                     (lid, str(src), "Movie.mkv", st.st_size, st.st_mtime_ns)).lastrowid
    jid = jobs.enqueue(db, [mid], "balanced", hardware="gpu")["added"][0]
    job = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
    db.execute("INSERT INTO settings(key,value) VALUES ('verified_hw_encoders',?),('hw_split_encode',?)",
               (json.dumps(["nvenc_h265_10bit"]), json.dumps(_measured())))
    pool.hb = SimpleNamespace(path="hb", version="1.0", encoders=["nvenc_h265_10bit", "x265_10bit"])

    info = MediaInfo(duration_s=10, video_stream_count=1, width=3840, height=2160, video_codec="h264")
    monkeypatch.setattr("mediaopt.worker.probe", lambda *a, **k: (info, {}))
    monkeypatch.setattr("mediaopt.subtracks.add_to_video", lambda *a, **k: None)
    monkeypatch.setattr(verify, "verify_output",
                        lambda *a, **k: verify.VerifyResult(ok=True, output_info=info))
    attempts = []

    def fake_encode(job_id, cmd, log):
        attempts.append(cmd)
        if "-x" in cmd:
            raise RuntimeError("split encode unsupported")
        Path(cmd[cmd.index("-o") + 1]).write_bytes(b"ok")

    monkeypatch.setattr(pool, "_encode", fake_encode)
    pool.run_job(job)
    assert len(attempts) == 2
    assert "-x" in attempts[0] and "-x" not in attempts[1]
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "completed"


@pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
def test_real_measure_hw_verify_if_cuda_available(tmp_path):
    clip = tmp_path / "clip4k.mkv"
    try:
        ffmpeg._make(clip, ["-i", "testsrc2=size=3840x2160:rate=24:duration=3",
                            "-vf", "noise=alls=14:allf=t,format=p010le",
                            "-c:v", "hevc_nvenc", "-profile:v", "main10", "-b:v", "30M"], None, 60)
    except RuntimeError:
        pytest.skip("CUDA hardware encoder not available")
    res = verify.measure_hw_verify(str(clip), 72, None, tmp_path)
    assert res is not None and res["cpu_fps"] > 0 and res["gpu_fps"] > 0
    assert not (tmp_path / "verify-corrupt-test.mkv").exists()


def test_measure_cpu_encoder_parses_and_cleans_up(tmp_path, monkeypatch):
    def fake_run(cmd, **kw):
        out = Path(cmd[cmd.index("-o") + 1])
        out.write_bytes(b"ok")
        return subprocess.CompletedProcess(cmd, 0, b"", b"average encoding speed for job is 42.3 fps")

    monkeypatch.setattr(handbrake.subprocess, "run", fake_run)
    fps = handbrake.measure_cpu_encoder("hb", "x265_10bit", "sample.mkv", tmp_path)
    assert fps == 42.3
    assert list(tmp_path.iterdir()) == []


def test_post_update_hw_test_needed_and_dismiss(app_env, monkeypatch):
    from mediaopt import __version__
    app, client = app_env
    app.state.pool.hb = SimpleNamespace(
        path="hb", version="1.11.2",
        encoders=["x264", "x265_10bit", "svt_av1_10bit", "nvenc_h265_10bit"],
        hardware_encoders=["nvenc_h265_10bit"],
    )
    monkeypatch.setattr("mediaopt.api.app.find_executable", lambda name, override=None: f"{name}.exe")
    monkeypatch.setattr("mediaopt.engines.ffmpeg.make_test_clip", lambda clip, ff=None: clip.write_bytes(b"clip"))
    monkeypatch.setattr("mediaopt.engines.ffmpeg.make_4k_clip", lambda clip, dec, ff=None: clip.write_bytes(b"clip"))
    monkeypatch.setattr("mediaopt.engines.handbrake.test_encoder", lambda *a, **k: True)
    monkeypatch.setattr("mediaopt.engines.handbrake.measure_cpu_encoder", lambda exe, enc, *a, **k: 88.5)
    monkeypatch.setattr("mediaopt.engines.handbrake.measure_decoding",
                        lambda *a, **k: {"cpu_fps": 60.0, "gpu_fps": 120.0})
    monkeypatch.setattr("mediaopt.engines.handbrake.measure_split_encode",
                        lambda *a, **k: {"base_fps": 60.0, "split_fps": 75.0, "size_ratio": 1.0})
    monkeypatch.setattr("mediaopt.engines.verify.measure_hw_verify",
                        lambda *a, **k: {"cpu_fps": 100.0, "gpu_fps": 200.0})

    # Before first-time setup completes, Welcome handles testing rather than post-update modal.
    s0 = client.get("/api/system/status").json()
    assert s0["hw_test_needed"] is False and s0["hw_tested_version"] is None

    # After setup is complete and version hasn't been tested yet, prompt appears.
    assert client.put("/api/settings/welcome_done", json={"value": True}).status_code == 200
    s1 = client.get("/api/system/status").json()
    assert s1["hw_test_needed"] is True

    # Validation for hw_test_dismissed_version.
    for bad in (True, 123, "", "x" * 41, ["0.1.7.13"]):
        assert client.put("/api/settings/hw_test_dismissed_version", json={"value": bad}).status_code == 400

    # Dismissing for this version suppresses the prompt.
    assert client.put("/api/settings/hw_test_dismissed_version", json={"value": __version__}).status_code == 200
    assert client.get("/api/system/status").json()["hw_test_needed"] is False

    # Running the hardware test clears dismissal, stores cpu_encoders and tested version.
    res = client.post("/api/system/hardware-test")
    assert res.status_code == 200
    data = res.json()
    assert data["tested_version"] == __version__
    assert data["cpu_encoders"] == {"x265_10bit": 88.5, "svt_av1_10bit": 88.5, "x264": 88.5}
    s2 = client.get("/api/system/status").json()
    assert s2["hw_test_needed"] is False and s2["hw_tested_version"] == __version__
    assert s2["cpu_encoders"] == {"x265_10bit": 88.5, "svt_av1_10bit": 88.5, "x264": 88.5}
    assert client.get("/api/settings").json()["hw_test_dismissed_version"] is None


def test_worker_dv_profile_7_nvdec_policy_and_fallback(app_env, tmp_path, monkeypatch):
    app, _ = app_env
    db, pool = app.state.db, app.state.pool
    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()
    src = lib_dir / "Disc.mkv"
    src.write_bytes(b"source-data")
    st = src.stat()
    lid = db.execute("INSERT INTO libraries(name,kind,root_path,protection_mode) VALUES ('L','movies',?,'dry_run')",
                     (str(lib_dir),)).lastrowid
    mid = db.execute("INSERT INTO media_files(library_id,path,rel_path,size_bytes,mtime_ns,status) "
                     "VALUES (?,?,?,?,?,'eligible')",
                     (lid, str(src), "Disc.mkv", st.st_size, st.st_mtime_ns)).lastrowid

    dv7 = dynamic_hdr.Dynamic(7, 6)
    info = MediaInfo(duration_s=10, video_stream_count=1, width=3840, height=2160,
                     video_codec="hevc", hdr="DV+HDR10", color_transfer="smpte2084")

    class _FakeExtraction:
        def __init__(self, _src, _found, folder, _ff):
            self.folder = Path(folder)
            self.folder.mkdir(parents=True, exist_ok=True)

        def stop(self):
            pass

    monkeypatch.setattr("mediaopt.worker.probe", lambda *a, **k: (info, {}))
    monkeypatch.setattr("mediaopt.subtracks.add_to_video", lambda *a, **k: None)
    monkeypatch.setattr(dynamic_hdr, "read", lambda *a, **k: dv7)
    monkeypatch.setattr(dynamic_hdr, "missing_tools", lambda: [])
    monkeypatch.setattr(dynamic_hdr, "Extraction", _FakeExtraction)
    monkeypatch.setattr(pool, "_put_back", lambda *a, **k: None)
    monkeypatch.setattr(verify, "verify_output",
                        lambda *a, **k: verify.VerifyResult(ok=True, output_info=info))

    real_get = profiles.get

    def run_case(verified, encoders, hardware, hw_decoding, profile_overrides=None, fail_nvdec=False):
        db.execute("DELETE FROM settings WHERE key IN ('verified_hw_encoders','hw_decoding','hw_split_encode')")
        db.execute("INSERT INTO settings(key,value) VALUES ('verified_hw_encoders',?),('hw_decoding',?),"
                   "('hw_split_encode',?)",
                   (json.dumps(verified), json.dumps(hw_decoding), json.dumps(_measured())))
        pool.hb = SimpleNamespace(path="hb", version="1.11.2", encoders=encoders)
        if profile_overrides:
            monkeypatch.setattr(profiles, "get",
                                lambda name, d=None: {**real_get(name, d), **profile_overrides})
        else:
            monkeypatch.setattr(profiles, "get", real_get)
        jid = jobs.enqueue(db, [mid], "balanced", hardware=hardware)["added"][0]
        job = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
        attempts = []

        def fake_encode(job_id, cmd, log):
            attempts.append(cmd)
            if fail_nvdec and "--enable-hw-decoding" in cmd:
                raise RuntimeError("nvdec rejected stream")
            Path(cmd[cmd.index("-o") + 1]).write_bytes(b"ok")

        monkeypatch.setattr(pool, "_encode", fake_encode)
        pool.run_job(job)
        status = db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"]
        return status, attempts

    # 1. DV7 + NVENC: uses both NVDEC decoding and split-frame encoding.
    status, attempts = run_case(
        ["nvenc_h265_10bit"], ["nvenc_h265_10bit", "x265_10bit"], "gpu",
        {"nvdec": {"cpu_fps": 60.0, "gpu_fps": 130.0}},
    )
    assert status == "completed" and len(attempts) == 1
    cmd = attempts[0]
    assert "--enable-hw-decoding" in cmd and cmd[cmd.index("--enable-hw-decoding") + 1] == "nvdec"
    assert "-x" in cmd and cmd[cmd.index("-x") + 1] == "split_encode_mode=forced"

    # 2. DV7 + CPU encoder (even with decoding='gpu'): keeps CPU decoding.
    status, attempts = run_case(
        ["nvenc_h265_10bit"], ["nvenc_h265_10bit", "x265_10bit"], "cpu",
        {"nvdec": {"cpu_fps": 60.0, "gpu_fps": 130.0}},
        profile_overrides={"decoding": "gpu"},
    )
    assert status == "completed" and len(attempts) == 1
    assert "--enable-hw-decoding" not in attempts[0]

    # 3. DV7 + QSV (even with decoding='gpu'): keeps CPU decoding.
    status, attempts = run_case(
        ["qsv_h265_10bit"], ["qsv_h265_10bit", "x265_10bit"], "gpu",
        {"qsv": {"cpu_fps": 60.0, "gpu_fps": 130.0}},
        profile_overrides={"decoding": "gpu"},
    )
    assert status == "completed" and len(attempts) == 1
    assert "--enable-hw-decoding" not in attempts[0]

    # 4. DV7 + NVENC when NVDEC fails: retries without split-frame, then falls back to CPU decode.
    status, attempts = run_case(
        ["nvenc_h265_10bit"], ["nvenc_h265_10bit", "x265_10bit"], "gpu",
        {"nvdec": {"cpu_fps": 60.0, "gpu_fps": 130.0}},
        fail_nvdec=True,
    )
    assert status == "completed" and len(attempts) == 3
    assert "--enable-hw-decoding" in attempts[0] and "-x" in attempts[0]
    assert "--enable-hw-decoding" in attempts[1] and "-x" not in attempts[1]
    assert "--enable-hw-decoding" not in attempts[2] and "-x" not in attempts[2]


@pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
def test_real_nvdec_decodes_dv_profile_7_if_available(tmp_path):
    hb = find_executable("HandBrakeCLI")
    ff = find_executable("ffmpeg")
    fp = find_executable("ffprobe")
    dovi = find_executable("dovi_tool")
    mkv = find_executable("mkvmerge")
    if not all((hb, ff, fp, dovi, mkv)):
        pytest.skip("requires HandBrakeCLI, ffmpeg, ffprobe, dovi_tool, and mkvmerge")

    secs = 3
    frames = secs * 24
    bl = tmp_path / "bl.hevc"
    bl_proc = subprocess.run([
        ff, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size=3840x2160:rate=24:duration={secs}",
        "-vf", "setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc",
        "-c:v", "hevc_nvenc", "-profile:v", "main10", "-pix_fmt", "p010le", "-cq", "22",
        "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
        "-f", "hevc", str(bl),
    ], capture_output=True, timeout=60)
    if bl_proc.returncode != 0 or not bl.exists():
        pytest.skip("hevc_nvenc not available")

    el_raw = tmp_path / "el_raw.hevc"
    subprocess.run([
        ff, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size=1920x1080:rate=24:duration={secs}",
        "-c:v", "hevc_nvenc", "-profile:v", "main10", "-pix_fmt", "p010le", "-cq", "26",
        "-f", "hevc", str(el_raw),
    ], check=True, capture_output=True, timeout=60)

    rpu_json = tmp_path / "rpu.json"
    rpu_json.write_text(json.dumps({
        "cm_version": "V29", "profile": "8.1", "length": frames,
        "level6": {
            "max_display_mastering_luminance": 1000, "min_display_mastering_luminance": 1,
            "max_content_light_level": 1000, "max_frame_average_light_level": 400,
        },
    }))
    rpu8, rpu7, ed = tmp_path / "rpu8.bin", tmp_path / "rpu7.bin", tmp_path / "ed.json"
    ed.write_text(json.dumps({"mode": 1}))
    subprocess.run([dovi, "generate", "-j", str(rpu_json), "-o", str(rpu8)],
                   check=True, capture_output=True, timeout=60)
    subprocess.run([dovi, "editor", "-i", str(rpu8), "-j", str(ed), "-o", str(rpu7)],
                   check=True, capture_output=True, timeout=60)
    el_rpu, dv7_hevc, src = tmp_path / "el_rpu.hevc", tmp_path / "dv7.hevc", tmp_path / "dv7.mkv"
    subprocess.run([dovi, "inject-rpu", "-i", str(el_raw), "--rpu-in", str(rpu7), "-o", str(el_rpu)],
                   check=True, capture_output=True, timeout=60)
    subprocess.run([dovi, "mux", "--bl", str(bl), "--el", str(el_rpu), "-o", str(dv7_hevc)],
                   check=True, capture_output=True, timeout=60)
    subprocess.run([mkv, "-q", "-o", str(src), "--default-duration", "0:24p", str(dv7_hevc)],
                   check=True, capture_output=True, timeout=60)

    assert dynamic_hdr.read(str(src), fp).dv_profile == 7

    out_cpu, out_gpu = tmp_path / "out_cpu.mkv", tmp_path / "out_gpu.mkv"
    for out, extra in ((out_cpu, []), (out_gpu, ["--enable-hw-decoding", "nvdec"])):
        r = subprocess.run([
            hb, "-i", str(src), "-o", str(out),
            "-f", "av_mkv", "-e", "nvenc_h265_10bit", "--encoder-preset", "slowest", "-q", "18",
            "--no-hdr-dynamic-metadata", "-a", "none", "-s", "none", *extra,
        ], capture_output=True, timeout=120)
        assert r.returncode == 0 and out.exists() and out.stat().st_size > 0

    for out in (out_cpu, out_gpu):
        fc = subprocess.run([
            fp, "-v", "error", "-count_packets", "-select_streams", "V:0",
            "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(out),
        ], check=True, capture_output=True, text=True, timeout=60).stdout.strip()
        assert fc == str(frames)

    assert out_cpu.stat().st_size == out_gpu.stat().st_size
    cmp = subprocess.run([
        ff, "-hide_banner", "-i", str(out_cpu), "-i", str(out_gpu),
        "-lavfi", "ssim", "-f", "null", "-",
    ], check=True, capture_output=True, text=True, timeout=60)
    assert "All:1.000000" in cmp.stderr
