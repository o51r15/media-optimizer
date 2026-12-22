"""Replacement and upgrade regressions. Only disposable folders and generated clips."""
import json
import os
from pathlib import Path

import pytest
from conftest import HAVE_ENGINES
from test_choices import _waiting
from test_movein import _job, _library, _video

from mediaopt import jobs, movein, pathmap, replace
from mediaopt.db import Database
from mediaopt.replace import Journal, ReplaceError, Replacer, sha256_file


def _pending(folder, db, title="Movie", when="2026-12-15 10:00:00"):
    lib = folder / "movies"
    lib.mkdir(parents=True)
    src = lib / f"{title}.mkv"
    src.write_bytes(b"original-" + title.encode())
    st = src.stat()
    lid = _library(db, str(lib), name=title)
    mid = _video(db, lid, str(src), status="review_required", size_bytes=st.st_size, mtime_ns=st.st_mtime_ns)
    out = folder / "work" / "job-1.mkv"
    out.parent.mkdir(exist_ok=True)
    out.write_bytes(title.encode())
    jid = _job(db, mid, "review_required", when, output_path=str(out), verified_sha256=sha256_file(str(out)),
               output_size=out.stat().st_size, source_size=st.st_size, source_mtime_ns=st.st_mtime_ns)
    return jid, src, out


@pytest.mark.skipif(not HAVE_ENGINES, reason="needs HandBrake and FFmpeg")
def test_same_size_edit_after_real_verification(app_env, library):
    app, client, _, m, job, out = _waiting(app_env, library)
    src = Path(m["path"])
    original = src.read_bytes()
    assert job["verified_sha256"] == sha256_file(str(out))
    app.state.pool._take_review(job["id"]).close()  # simulate losing the Windows write guard
    out.write_bytes(bytes(job["output_size"]))
    r = client.post(f"/api/jobs/{job['id']}/approve?keep_original=false")
    assert r.status_code == 500 and "changed after it was checked" in r.text
    assert src.read_bytes() == original and out.exists()
    assert app.state.db.one("SELECT status FROM jobs")["status"] == "failed"


@pytest.mark.skipif(os.name != "nt" or not HAVE_ENGINES, reason="needs Windows and the engines")
@pytest.mark.parametrize("action", ["approve", "reject"])
def test_review_reuses_protected_saved_bytes(app_env, library, monkeypatch, action):
    app, client, _, m, job, out = _waiting(app_env, library)
    src = Path(m["path"])
    expected = out.read_bytes() if action == "approve" else src.read_bytes()
    guard = app.state.pool._reviews[job["id"]]
    with pytest.raises(PermissionError), out.open("r+b"):
        pass

    def no_reread(*args, **kwargs):
        pytest.fail("a protected waiting file was read again")
    monkeypatch.setattr(replace, "_hash_stream", no_reread)
    response = client.post(f"/api/jobs/{job['id']}/{action}")
    assert response.status_code == 200, response.text
    assert guard.file is None and not app.state.pool._reviews
    assert not out.exists() and src.read_bytes() == expected
    with src.open("r+b"):
        pass


@pytest.mark.skipif(os.name != "nt" or not HAVE_ENGINES, reason="needs Windows and the engines")
@pytest.mark.parametrize("action", ["approve", "reject"])
def test_review_name_reused_while_protected(app_env, library, action):
    app, client, _, m, job, out = _waiting(app_env, library)
    src = Path(m["path"])
    original, st = src.read_bytes(), out.stat()
    moved = out.rename(out.with_suffix(".moved"))
    other = bytes(st.st_size)
    out.write_bytes(other)
    os.utime(out, ns=(st.st_atime_ns, st.st_mtime_ns))
    response = client.post(f"/api/jobs/{job['id']}/{action}")
    assert response.status_code == (500 if action == "approve" else 200)
    assert src.read_bytes() == original and out.read_bytes() == other
    assert sha256_file(moved) == job["verified_sha256"]
    assert not app.state.pool._reviews


@pytest.mark.parametrize("mode", ["auto_replace", "auto_recovery"])
def test_automatic_replacement_checks_digest_and_keeps_original(app_env, tmp_path, mode):
    app, _ = app_env
    db = app.state.db
    jid, src, out = _pending(tmp_path, db)
    jobs.set_status(db, jid, "verifying")
    out.write_bytes(b"other")
    with pytest.raises(ReplaceError, match="changed after"):
        app.state.pool.finish_replacement(jid, mode)
    assert src.read_bytes() == b"original-Movie" and out.read_bytes() == b"other"


@pytest.mark.skipif(os.name != "nt", reason="needs Windows sharing semantics")
def test_review_guard_released_at_shutdown(app_env, tmp_path):
    app, _ = app_env
    src = tmp_path / "test.mkv"
    src.write_bytes(b"abc")
    guard = replace.ReviewGuard()
    guard.read(str(src), None)
    app.state.pool._reviews[1] = guard
    app.state.pool.stop()
    assert guard.file is None and not app.state.pool._reviews
    src.write_bytes(b"def")


@pytest.mark.skipif(os.name != "nt", reason="needs Windows sharing semantics")
@pytest.mark.parametrize("blocked", ["first", "final", "unsupported"])
def test_share_without_rename_support_falls_back(tmp_path, monkeypatch, blocked):
    src, out = tmp_path / "old.mkv", tmp_path / "new.mkv"
    src.write_bytes(b"original")
    st = src.stat()
    out.write_bytes(b"new")
    guard = replace.ReviewGuard()
    if blocked == "unsupported":
        def unavailable(*a, **kw):
            raise OSError("no protection")
        monkeypatch.setattr(replace, "_protected_open", unavailable)
    digest = guard.read(str(out), None)
    reads = []
    real_hash = replace._hash_stream

    def count(*a, **kw):
        reads.append(1)
        return real_hash(*a, **kw)

    real_rename, real_replace = os.rename, os.replace

    def rename(a, b):
        if blocked == "first" and guard.file and Path(a) == out:
            raise PermissionError("share cannot rename an open file")
        real_rename(a, b)

    def move(a, b):
        if blocked == "final" and guard.file and Path(b) == src:
            raise PermissionError("share cannot rename an open file")
        real_replace(a, b)

    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr(os, "replace", move)
    monkeypatch.setattr(replace, "_hash_stream", count)
    try:
        Replacer(tmp_path / "journals").replace(1, str(src), str(out), "auto_replace", st.st_size,
                                                st.st_mtime_ns, expected_digest=digest, guard=guard)
        assert reads and src.read_bytes() == b"new" and not out.exists()
    finally:
        guard.close()


def test_unverified_legacy_conversion_cannot_be_approved(app_env, tmp_path):
    app, client = app_env
    jid, src, out = _pending(tmp_path, app.state.db)
    app.state.db.execute("UPDATE jobs SET verified_sha256=NULL")
    r = client.post(f"/api/jobs/{jid}/approve")
    assert r.status_code == 500 and "convert again" in r.text
    assert src.read_bytes() == b"original-Movie" and out.is_file()


@pytest.mark.parametrize("damaged", [b"x", b"bad"])
def test_same_extension_rollback_restores_original(tmp_path, monkeypatch, damaged):
    src, out = tmp_path / "movie.mkv", tmp_path / "converted.mkv"
    src.write_bytes(b"original")
    out.write_bytes(b"new")
    st = src.stat()
    real = os.replace

    def damage(a, b):
        real(a, b)
        if Path(b) == src:
            src.write_bytes(damaged)

    monkeypatch.setattr(os, "replace", damage)
    rep = Replacer(tmp_path / "journals")
    with pytest.raises(ReplaceError):
        rep.replace(3, str(src), str(out), "auto_replace", st.st_size, st.st_mtime_ns)
    assert src.read_bytes() == b"original" and out.read_bytes() == damaged
    assert not rep.recover_all()


@pytest.mark.parametrize("suffix", ["", ".previous"])
def test_stranded_backup_blocks_retry(tmp_path, suffix):
    src, out = tmp_path / "movie.mkv", tmp_path / "new.mkv"
    src.write_bytes(b"current")
    backup = Path(Replacer.hidden(str(src) + suffix, "original"))
    backup.write_bytes(b"stranded")
    out.write_bytes(b"new")
    st = src.stat()
    with pytest.raises(ReplaceError, match="backup"):
        Replacer(tmp_path / "journal").replace(3, str(src), str(out), "auto_recovery", st.st_size, st.st_mtime_ns)
    assert backup.read_bytes() == b"stranded" and src.read_bytes() == b"current" and out.is_file()


@pytest.mark.parametrize("step", ["swapping", "swapped"])
def test_offline_library_defers_then_recovers(tmp_path, step):
    rep = Replacer(tmp_path / "journal")
    folder = tmp_path / "share"
    folder.mkdir()
    src, out = folder / "movie.mkv", folder / "new.mkv"
    src.write_bytes(b"original")
    out.write_bytes(b"new")
    st = src.stat()
    j = Journal("test", 1, str(src), str(out), rep.hidden(str(src), "staged"), rep.hidden(str(src), "original"),
                str(src), "auto_replace", None, st.st_size, st.st_mtime_ns, step=step, output_size=3,
                digest=sha256_file(str(out)))
    rep._write(j)
    src.rename(j.backup)
    out.rename(src if step == "swapped" else j.staged)
    offline = tmp_path / "offline"
    folder.rename(offline)
    assert rep.recover_all()[0]["action"] == "recovery deferred"
    assert (rep.journal_dir / "test.json").exists()
    offline.rename(folder)
    if step == "swapped":
        src.write_bytes(b"bad")
        assert rep.recover_all()[0]["action"] == "recovery deferred"
        assert Path(j.backup).read_bytes() == b"original"
        src.write_bytes(b"new")
    seen = []
    rep.recover_all(progress=lambda jid: lambda done, total: seen.append((jid, done, total)))
    assert seen == ([(1, 0, 3), (1, 3, 3)] if step == "swapped" else [])
    assert src.read_bytes() == (b"new" if step == "swapped" else b"original")
    assert not rep.recover_all()


@pytest.mark.parametrize("valid", [False, True])
def test_interrupted_without_journal_leaves_replacing(app_env, tmp_path, valid):
    app, _ = app_env
    db = app.state.db
    jid, src, out = _pending(tmp_path, db)
    jobs.set_status(db, jid, "replacing")
    if not valid:
        out.write_bytes(b"other")
    app.state.pool.startup_recovery()
    assert db.one("SELECT status FROM jobs")["status"] == ("review_required" if valid else "failed")
    assert src.read_bytes() == b"original-Movie" and out.exists()


def test_dead_tray_cannot_interrupt_recovery(app_env, tmp_path):
    app, _ = app_env
    jid, src, out = _pending(tmp_path, app.state.db)
    jobs.set_status(app.state.db, jid, "replacing")

    def closed(*args):
        raise BrokenPipeError()

    app.state.pool.on_recovery = closed
    app.state.pool.startup_recovery()
    assert app.state.db.one("SELECT status FROM jobs")["status"] == "review_required"
    assert src.read_bytes() == b"original-Movie" and out.exists()


def test_failed_recovery_reports_truth_then_retries(app_env, tmp_path, monkeypatch):
    app, client = app_env
    db = app.state.db
    jid, src, _ = _pending(tmp_path, db)

    def offline(*args):
        raise OSError("recovery drive offline")

    with monkeypatch.context() as m:
        m.setattr(replace, "verified_move", offline)
        r = client.post(f"/api/jobs/{jid}/approve?keep_original=true")
    assert r.status_code == 500 and "original kept" not in r.text
    assert "original restored" not in db.one("SELECT message FROM jobs")["message"]
    assert src.read_bytes() == b"Movie"
    assert next(src.parent.glob("*.mediaopt-original")).read_bytes() == b"original-Movie"
    app.state.pool.startup_recovery()
    assert db.one("SELECT status, replacement_state FROM jobs") == {"status": "completed",
                                                                   "replacement_state": "retained"}
    assert client.get("/api/stats").json()["actual_recovered_bytes"] == 0
    assert not app.state.pool.replacer.recover_all()


def test_pending_deletion_counts_only_after_success(app_env, tmp_path, monkeypatch):
    app, client = app_env
    db = app.state.db
    jid, _, _ = _pending(tmp_path, db)
    with monkeypatch.context() as m:
        m.setattr(replace, "_delete", lambda p: False)
        assert client.post(f"/api/jobs/{jid}/approve?keep_original=false").status_code == 200
    stats = client.get("/api/stats").json()
    assert stats["actual_recovered_bytes"] == 0 and stats["compression_savings_bytes"] == 9
    app.state.pool.startup_recovery()
    db.execute("UPDATE jobs SET message='independent of the wording'")
    assert client.get("/api/stats").json()["actual_recovered_bytes"] == 9


@pytest.mark.parametrize("account_newer", [True, False])
def test_two_installs_same_job_filename_and_interrupted_publish(tmp_path, monkeypatch, account_newer):
    old, main = tmp_path / "account", tmp_path / "service"
    for folder, title in ((old, "MovieA"), (main, "MovieB")):
        folder.mkdir()
        db = Database(folder / movein.DB)
        when = "2030-01-01" if (folder == old) == account_newer else "2026-01-01"
        jid, src, out = _pending(folder, db, title, when)
        db.close()
        rep = Replacer(folder / "journal")
        st = src.stat()
        rep._write(Journal("same", jid, str(src), str(out), "stage", "backup", str(src), "auto_recovery",
                           None, st.st_size, st.st_mtime_ns))
    real = os.replace

    def stop(a, b):
        if Path(b).suffix == ".json":
            raise OSError("cut power")
        real(a, b)

    with monkeypatch.context() as m:
        m.setattr(os, "replace", stop)
        with pytest.raises(OSError, match="cut power"):
            movein.bring_in(old, main)
    assert movein.bring_in(old, main)
    assert movein.bring_in(old, main) is None
    db = Database(main / movein.DB)
    rows = db.query("SELECT j.id, m.path, j.output_path FROM jobs j JOIN media_files m ON m.id=j.media_id")
    db.close()
    assert len(rows) == 2 and len({r["output_path"] for r in rows}) == 2
    journals = [json.loads(p.read_text()) for p in (main / "journal").glob("*.json")]
    assert len(journals) == 2
    for r in rows:
        assert Path(r["output_path"]).read_text() == Path(r["path"]).stem
        [record] = [j for j in journals if j["job_id"] == r["id"]]
        assert record["original"] == r["path"] and record["output"] == r["output_path"]


@pytest.mark.parametrize("newer", ["account", "service"])
def test_upgrade_holds_two_journals_for_the_same_movie(tmp_path, newer):
    from mediaopt.worker import WorkerPool

    old, main = tmp_path / "account", tmp_path / "service"
    film = tmp_path / "shared" / "Example.mkv"
    film.parent.mkdir()
    film.write_bytes(b"original")
    st = film.stat()
    for home in (old, main):
        home.mkdir()
        db = Database(home / movein.DB)
        mid = _video(db, _library(db, str(film.parent)), str(film), status="replacing")
        out = home / "work" / "job-1.mkv"
        out.parent.mkdir()
        out.write_text(home.name)
        when = "2030-01-01" if home.name == newer else "2020-01-01"
        jid = _job(db, mid, "replacing", when, output_path=str(out), verified_sha256=sha256_file(str(out)),
                   source_size=st.st_size, source_mtime_ns=st.st_mtime_ns)
        db.close()
        Replacer(home / "journal")._write(Journal(
            "one", jid, str(film), str(out), str(film.with_suffix(".staged")), str(film.with_suffix(".backup")),
            str(film), "auto_recovery", None, st.st_size, st.st_mtime_ns))
    assert movein.bring_in(old, main)
    db = Database(main / movein.DB)
    pool = WorkerPool(db, main)
    pool.startup_recovery()
    rows = db.query("SELECT * FROM jobs")
    assert {Path(row["output_path"]).read_text() for row in rows} == {"account", "service"}
    assert all(row["status"] == "failed" and row["replacement_state"] == "deferred" for row in rows)
    assert len(list((main / "journal").glob("*.json"))) == 2
    assert film.read_bytes() == b"original"
    db.close()


def test_legacy_journal_cannot_remove_a_stage_outside_the_library(app_env, tmp_path):
    app, _ = app_env
    jid, src, out = _pending(tmp_path, app.state.db)
    st = src.stat()
    outside = tmp_path / "unrelated.txt"
    outside.write_bytes(b"unrelated")
    rep = app.state.pool.replacer
    rep._write(Journal("old", jid, str(src), str(out), str(outside), str(src.with_suffix(".backup")),
                       str(src), "auto_recovery", None, st.st_size, st.st_mtime_ns))
    app.state.pool.startup_recovery()
    assert rep.pending(jid) and outside.read_bytes() == b"unrelated"


def test_cancellation_preserves_a_changed_output(app_env, tmp_path):
    app, _ = app_env
    jid, src, out = _pending(tmp_path, app.state.db)
    out.write_bytes(b"other")
    jobs.set_status(app.state.db, jid, "cancelled")
    app.state.pool._cleanup_output(jid)
    assert out.read_bytes() == b"other" and src.read_bytes() == b"original-Movie"


def test_reject_does_not_delete_a_changed_output(app_env, tmp_path):
    app, client = app_env
    jid, src, out = _pending(tmp_path, app.state.db)
    out.write_bytes(b"other")
    assert client.post(f"/api/jobs/{jid}/reject").status_code == 200
    assert out.read_bytes() == b"other" and src.read_bytes() == b"original-Movie"


def test_no_savings_for_hardlinked_original(app_env, tmp_path):
    app, client = app_env
    jid, src, _ = _pending(tmp_path, app.state.db)
    partner = tmp_path / "seed.mkv"
    os.link(src, partner)
    assert client.post(f"/api/jobs/{jid}/approve?keep_original=false").status_code == 200
    assert partner.read_bytes() == b"original-Movie"
    assert client.get("/api/stats").json()["actual_recovered_bytes"] == 0


def test_legacy_journal_never_deletes_an_unverified_backup(tmp_path):
    src = tmp_path / "film.mkv"
    src.write_bytes(b"unverified")
    backup = tmp_path / "backup"
    backup.write_bytes(b"original")
    st = backup.stat()
    rep = Replacer(tmp_path / "journal")
    rep._write(Journal("old", 1, str(src), str(tmp_path / "temp"), str(tmp_path / "stage"), str(backup),
                       str(src), "auto_replace", None, st.st_size, st.st_mtime_ns, step="swapped"))
    rep.recover_all()
    assert next((tmp_path / ".mediaopt-recovery").iterdir()).read_bytes() == b"original"


def test_network_drive_mapped_inside_share():
    maps = [{"local": "R:\\Shows", "remote": "/tv"}, {"local": "S:\\TV", "remote": "/other"}]
    try:
        pathmap.same_drives({"R": r"\\server\media\TV", "S": r"\\server\media"})
        assert pathmap.to_remote(r"\\SERVER\media\tv\Shows\a.mkv", maps) == "/tv/a.mkv"
        assert pathmap.to_remote(r"S:\TV\Shows\a.mkv", maps) == "/tv/a.mkv"
        assert pathmap.to_remote(r"R:\Shows\a.mkv", maps) == "/tv/a.mkv"
        assert not pathmap.contains("R:\\", r"\\server\media\TV2\a.mkv")
        assert not pathmap.contains("R:\\", r"\\server\media\TV\..\a.mkv")
    finally:
        pathmap.same_drives({})
