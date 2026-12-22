"""Every step of a conversion shows how far it is."""
import os
import subprocess
import time
from pathlib import Path

import pytest
from conftest import HAVE_ENGINES

from mediaopt import replace
from mediaopt.engines import verify


class Seen:
    def __init__(self):
        self.calls = []

    def __call__(self, part, left, text):
        self.calls.append((part, left, text))

    def check(self):
        parts = [c[0] for c in self.calls]
        assert parts == sorted(parts) and parts[0] == 0 and parts[-1] == pytest.approx(1, abs=0.05), parts


@pytest.fixture
def small_chunks(monkeypatch):
    monkeypatch.setattr(replace, "CHUNK", 1000)


def test_copy_counts_writing_and_reading_back(tmp_path, small_chunks):
    src, seen = tmp_path / "a.mkv", Seen()
    src.write_bytes(os.urandom(5500))
    replace.verified_copy(str(src), str(tmp_path / "b.mkv"), seen)
    seen.check()
    labels = list(dict.fromkeys(c[2].split(":")[0] for c in seen.calls))
    assert labels == ["Copying the new file into place", "Checking the copy"]
    half = [c[0] for c in seen.calls if c[2].startswith("Checking")]
    assert half[0] == 0.5


def test_review_reports_both_checks_beside_the_original(tmp_path, small_chunks):
    original, output = tmp_path / "movie.mkv", tmp_path / "converted.mkv"
    original.write_bytes(b"original")
    converted = os.urandom(5500)
    output.write_bytes(converted)
    before, seen = original.stat(), Seen()
    replace.Replacer(tmp_path / "journal").replace(
        7, str(original), str(output), "auto_replace", before.st_size, before.st_mtime_ns,
        progress=seen, expected_digest=replace.sha256_file(str(output)))
    seen.check()
    assert any(0 < part < 0.5 and text.startswith("Checking the converted file") for part, _, text in seen.calls)
    assert any(0.5 < part < 1 and text.startswith("Checking the replacement") for part, _, text in seen.calls)
    assert original.read_bytes() == converted


def test_speed_and_time_left(monkeypatch):
    seen, now = Seen(), [0.0]
    monkeypatch.setattr(replace.time, "monotonic", lambda: now[0])
    m = replace._Meter(4 * 2**30, seen)
    now[0] = 10
    m.add(2**30)
    part, left, text = seen.calls[-1]
    assert (part, left) == (0.125, 70)  # 3 GB still to write and 4 to read back
    assert text == "Copying the new file into place: 1.0 of 4.0 GB, 107 MB/s"


def test_cancelling_a_copy_leaves_nothing_behind(tmp_path, small_chunks):
    original, out = tmp_path / "lib" / "a.mkv", tmp_path / "work" / "a.mkv"
    for p in (original, out):
        p.parent.mkdir()
        p.write_bytes(os.urandom(5000))

    def stop(part, left, text):
        if part > 0.3:
            raise RuntimeError("cancelled")
    with pytest.raises(RuntimeError, match="cancelled"):
        replace.place_separate_output(str(original), str(out), progress=stop)
    assert os.listdir(original.parent) == ["a.mkv"] and out.exists()


def test_original_moved_to_another_drive(tmp_path, small_chunks, monkeypatch):
    publish = replace.publish

    def other_drive(src, dst):
        if Path(src).parent != Path(dst).parent:
            raise OSError("not the same device")
        assert Path(src).suffix == ".partial" and not Path(dst).exists()
        publish(src, dst)

    monkeypatch.setattr(replace, "publish", other_drive)
    r, seen = replace.Replacer(tmp_path / "journal"), Seen()
    original, out = tmp_path / "lib" / "a.mkv", tmp_path / "work" / "a.mkv"
    for p in (original, out):
        p.parent.mkdir()
        p.write_bytes(os.urandom(5000))
    before = original.read_bytes()
    st = original.stat()
    r.replace(1, str(original), str(out), "auto_recovery", st.st_size, st.st_mtime_ns, str(tmp_path / "kept"),
              progress=seen)
    [kept] = (tmp_path / "kept").iterdir()
    assert kept.read_bytes() == before and kept.suffix != ".partial"
    labels = list(dict.fromkeys(c[2].split(":")[0] for c in seen.calls))
    assert labels == ["Copying the new file into place", "Checking the copy",
                      "Copying the original to the recovery folder"]


def test_failed_recovery_publication_preserves_backup(tmp_path, monkeypatch):
    backup = tmp_path / "original.mediaopt-original"
    kept = tmp_path / "kept" / "original.mkv"
    kept.parent.mkdir()
    backup.write_bytes(b"verified original")

    def fail(src, dst):
        if Path(src) == backup:
            raise OSError("not the same device")
        assert Path(src).parent == kept.parent and Path(src).read_bytes() == backup.read_bytes()
        raise PermissionError("recovery folder locked")

    monkeypatch.setattr(replace, "publish", fail)
    with pytest.raises(PermissionError, match="recovery folder locked"):
        replace.verified_move(str(backup), str(kept))
    assert backup.read_bytes() == b"verified original"
    assert not list(kept.parent.iterdir())


@pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
def test_decode_check(tmp_path):
    video = str(tmp_path / "a.mkv")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=640x360:d=130:r=10", "-c:v", "libx264",
                    "-preset", "ultrafast", video], check=True)
    for mode in ("full", "sample"):
        seen, procs = Seen(), []
        assert verify.decode_check(video, None, mode, 130.0, procs.append, progress=seen) == (True, "")
        seen.check()
        assert procs[-1] is None and procs[0].poll() == 0
    with open(video, "r+b") as f:
        f.seek(os.path.getsize(video) // 2)
        f.write(os.urandom(20000))
    ok, detail = verify.decode_check(video, None, "full", 130.0)
    assert not ok and detail

    def stop(part, left, text):
        if part:
            raise RuntimeError("cancelled")
    began, procs = time.monotonic(), []
    with pytest.raises(RuntimeError, match="cancelled"):
        verify.decode_check(video, None, "sample", 130.0, procs.append, progress=stop)
    assert procs[0].poll() is not None and time.monotonic() - began < 20
    assert verify.decode_check(video, None, "full", 130.0, timeout=0) == (False, "decode check timed out")


def test_step_times(app_env, monkeypatch):
    from mediaopt import jobs
    db, now = app_env[0].state.db, [1000.0]
    db.execute("INSERT INTO libraries(id, name, kind, root_path) VALUES (1, 'a', 'movies', 'C:/a')")
    db.execute("INSERT INTO media_files(id, library_id, path, rel_path, size_bytes, mtime_ns) "
               "VALUES (1, 1, 'C:/a/a.mkv', 'a.mkv', 1, 1)")
    db.execute("INSERT INTO jobs(id, media_id, profile, status, position) VALUES (1, 1, 'balanced', 'queued', 1)")
    monkeypatch.setattr(jobs.time, "time", lambda: now[0])

    def steps():
        return [(s["name"], s["seconds"], s["running"]) for s in jobs.list_jobs(db)[0]["steps"]]
    assert steps() == []  # also for conversions made before this was recorded
    jobs.begin_step(db, 1, "convert")
    now[0] += 90
    assert steps() == [("convert", 90, True)]
    jobs.begin_step(db, 1, "save")
    jobs.begin_step(db, 1, "save")
    now[0] += 10
    jobs.set_status(db, 1, "review_required")
    now[0] += 5000  # waiting for the approval does not count
    assert steps() == [("convert", 90, False), ("save", 10, False)]
    jobs.begin_step(db, 1, "save")
    now[0] += 2
    jobs.set_status(db, 1, "completed")
    assert steps() == [("convert", 90, False), ("save", 12, False)]


@pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
def test_a_conversion_records_its_steps(app_env, library):
    from test_e2e import _media, _run_next, _setup
    app, client, _ = _setup(app_env, library)
    client.post("/api/queue", json={"media_ids": [_media(client, "Test Movie")["id"]]})
    job = _run_next(app)
    assert job["status"] == "review_required", job["message"]
    shown = client.get("/api/queue", params={"status": "review_required"}).json()[0]
    assert [s["name"] for s in shown["steps"]] == ["prepare", "subtitles", "convert", "verify", "save"]
    assert not any(s["running"] for s in shown["steps"]) and shown["progress"] == 100
