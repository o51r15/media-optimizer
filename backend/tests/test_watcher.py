"""Watching folders: only finished files that are really new are queued."""
import os
import shutil
import sys
import time
from pathlib import Path

import pytest
from test_e2e import _setup

from mediaopt import replace, scanner
from mediaopt import watcher as watcher_mod
from mediaopt.db import Database
from mediaopt.watcher import Watcher, is_free

pytestmark = pytest.mark.skipif(not shutil.which("ffprobe"), reason="ffmpeg not installed")


@pytest.fixture
def env(app_env, library):
    """A watched library with its existing files recorded, and a clock the test moves."""
    app, client, lib_id = _setup(app_env, library, watch=True, auto_optimize=True)
    now = [1000.0]
    w = Watcher(app.state.db, app.state.scanner, clock=lambda: now[0])
    app.state.watcher.rescan_soon = w.rescan_soon
    w.tick()

    class Env:
        root, db, watcher, lib = library / "Movies", app.state.db, w, lib_id

        @staticmethod
        def look(seconds=0):
            now[0] += seconds
            w.tick()

        @classmethod
        def wait(cls, seconds=0):
            """Also waits, in real time, until a virus scanner or the like has let go of the new files. The app looks
            every few seconds and would take them the next time, but these tests look only once."""
            end = time.monotonic() + 15
            while not all(is_free(p) for p in w.pending() if os.path.exists(p)) and time.monotonic() < end:
                time.sleep(0.05)
            cls.look(seconds)

        @staticmethod
        def queued():
            return [os.path.basename(r["path"]) for r in app.state.db.query(
                "SELECT m.path FROM jobs j JOIN media_files m ON m.id=j.media_id ORDER BY j.id")]

        @staticmethod
        def patch(**kw):
            assert client.patch(f"/api/libraries/{lib_id}", json=kw).status_code == 200
    return Env


def _drop(env, name="New Film (2024)", source="Test Movie (2020)/Test Movie (2020).mkv"):
    target = env.root / name / f"{name}.mkv"
    target.parent.mkdir(exist_ok=True)
    shutil.copyfile(env.root / source, target)
    return target


def test_existing_files_are_left_alone(env):
    env.wait(10_000)
    env.wait(10_000)
    assert env.db.one("SELECT watch_baseline b FROM libraries")["b"] == 1
    assert env.queued() == []


def test_files_just_copied_in_are_still_existing_files(app_env, library):
    """Regression: files under a minute old were left out of the baseline and queued as new."""
    app, client = app_env
    app.state.scanner.stable_seconds = 60  # as in the real app
    root = library / "Movies"
    for f in root.rglob("*.mkv"):
        os.utime(f)
    half = root / "Half (2022)" / "Half (2022).mkv"
    half.parent.mkdir()
    data = (root / "Test Movie (2020)" / "Test Movie (2020).mkv").read_bytes()
    half.write_bytes(data[:5000])
    client.post("/api/libraries", json={"name": "m", "kind": "movies", "root_path": str(root), "min_savings_pct": 10,
                                        "profile": "storage_saver", "watch": True, "auto_optimize": True})
    now = [0.0]
    w = Watcher(app.state.db, app.state.scanner, clock=lambda: now[0])
    w.tick()
    half.write_bytes(data)  # the copy finishes after watching began
    w.add(1, str(half))
    app.state.scanner.stable_seconds = 0
    for _ in range(4):
        now[0] += 1000
        w.tick()
    assert [j["title"] for j in client.get("/api/queue").json()] == ["Half"]


def test_new_file_queued_after_it_settles(env):
    f = _drop(env)
    env.watcher.add(env.lib, str(f))
    env.wait()
    env.wait(119)
    assert env.queued() == []
    env.wait(2)
    assert env.queued() == [f.name] and env.watcher.pending() == []
    env.wait(5000)
    assert env.queued() == [f.name]


def test_growing_file_starts_the_wait_again(env):
    f = _drop(env)
    data = f.read_bytes()
    f.write_bytes(data[: len(data) // 2])
    env.watcher.add(env.lib, str(f))
    env.wait()
    env.wait(100)
    f.write_bytes(data)
    env.wait(100)
    env.wait(100)
    assert env.queued() == []
    env.wait(30)
    assert env.queued() == [f.name]


def test_found_by_the_regular_rescan_without_notifications(env):
    f = _drop(env)
    env.wait(60)
    assert env.watcher.pending() == []
    env.wait(15 * 60)
    env.wait(121)
    assert env.queued() == [f.name]


def test_half_copied_file_seen_by_a_scan_is_analysed_again(env):
    f = _drop(env)
    data = f.read_bytes()
    f.write_bytes(data[:3000])
    env.wait(15 * 60)
    assert env.db.one("SELECT probe_error e FROM media_files WHERE path=?", (str(f),))["e"]
    f.write_bytes(data)
    env.wait()
    env.wait(121)
    assert env.queued() == [f.name]


def test_only_recorded_when_automatic_is_off(env):
    env.patch(auto_optimize=False)
    f = _drop(env)
    env.watcher.add(env.lib, str(f))
    env.wait()
    env.wait(121)
    assert env.queued() == []
    assert env.db.one("SELECT status s FROM media_files WHERE path=?", (str(f),))["s"] == "eligible"
    env.patch(auto_optimize=True)  # what was already seen does not suddenly count as new
    env.wait(5000)
    assert env.queued() == []


def test_switching_watching_back_on_takes_a_new_baseline(env):
    env.patch(watch=False)
    _drop(env)
    env.wait(5000)
    env.patch(watch=True)
    env.wait(1)
    env.wait(5000)
    env.wait(5000)
    assert env.queued() == []


def test_own_files_and_excluded_folders_are_never_queued(env):
    recovery = env.root / "Kept originals"
    recovery.mkdir()
    env.patch(recovery_path=str(recovery), ignore_patterns=["*/Extras/*"])
    source = env.root / "Test Movie (2020)" / "Test Movie (2020).mkv"
    copy = env.root.parent / "copy.mkv"
    shutil.copyfile(source, copy)
    made = [Path(replace.place_separate_output(str(source), str(copy))), recovery / "old.mkv",
            env.root / "Test Movie (2020)" / "Extras" / "x.mkv", env.root / ".mediaopt-recovery" / "y.mkv"]
    for f in made[1:]:
        f.parent.mkdir(exist_ok=True)
        shutil.copyfile(source, f)
    for f in made:
        env.watcher.add(env.lib, str(f))
    for _ in range(3):
        env.wait(1000)
    assert env.queued() == [] and env.watcher.pending() == []


def test_upgrade_of_an_optimised_file_counts_as_new(env):
    f = env.root / "Big Buck Test (2019)" / "Big Buck Test (2019).mp4"
    env.db.execute("UPDATE media_files SET status='completed', optimized_profile='storage_saver' WHERE path=?",
                   (str(f),))
    shutil.copyfile(env.root / "Test Movie (2020)" / "Test Movie (2020).mkv", f)
    env.watcher.add(env.lib, str(f))
    env.wait()
    env.wait(121)
    assert env.queued() == [f.name]


def test_our_own_replacement_is_not_new(env):
    f = str(env.root / "Big Buck Test (2019)" / "Big Buck Test (2019).mp4")
    scanner.rescan_one(env.db, f)
    assert env.db.one("SELECT arrived a FROM media_files WHERE path=?", (f,))["a"] == 0


def test_unreachable_folder_takes_no_baseline(tmp_path, app_env):
    app, client = app_env
    root = tmp_path / "share"
    root.mkdir()
    client.post("/api/libraries", json={"name": "s", "kind": "movies", "root_path": str(root), "watch": True})
    root.rmdir()
    Watcher(app.state.db, app.state.scanner).tick()
    assert app.state.db.one("SELECT watch_baseline b FROM libraries")["b"] == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file locks")
def test_concurrent_readers_allowed_but_writers_wait(env):
    f = _drop(env)
    env.watcher.add(env.lib, str(f))
    with open(f, "rb"):
        assert is_free(str(f))
    with open(f, "r+b"):
        assert not is_free(str(f))
        env.look()
        env.look(500)
        assert env.queued() == []
    assert is_free(str(f))
    env.wait(1)
    assert env.queued() == [f.name]


def test_real_notifications(env, monkeypatch):
    """The running watcher reacts to a copied file and to a folder moved in, well before the rescan."""
    monkeypatch.setattr(watcher_mod, "TICK_SECONDS", 0.2)
    env.db.execute("UPDATE libraries SET settle_seconds=1")
    env.db.execute("INSERT INTO settings(key, value) VALUES ('watch_rescan_minutes','60')")
    outside = env.root.parent / "Moved Film (2023)"
    outside.mkdir()
    shutil.copyfile(env.root / "Test Movie (2020)" / "Test Movie (2020).mkv", outside / "Moved Film (2023).mkv")
    w = Watcher(env.db, env.watcher.scanner)
    w.start()
    try:
        time.sleep(1.5)
        f = _drop(env)
        os.rename(outside, env.root / outside.name)
        end = time.time() + 20
        while time.time() < end and len(env.queued()) < 2:
            time.sleep(0.2)
    finally:
        w.stop()
    assert sorted(env.queued()) == ["Moved Film (2023).mkv", f.name]


def test_settings_checked(app_env, tmp_path):
    _, client = app_env
    body = {"name": "a", "kind": "movies", "root_path": str(tmp_path)}
    assert client.post("/api/libraries", json={**body, "settle_seconds": 1}).status_code == 422
    lib = client.post("/api/libraries", json=body).json()
    assert (lib["watch"], lib["auto_optimize"], lib["settle_seconds"]) == (0, 0, 120)
    assert client.put("/api/settings/watch_rescan_minutes", json={"value": 0}).status_code == 400
    assert client.put("/api/settings/watch_rescan_minutes", json={"value": 30}).status_code == 200


def test_database_keeps_old_libraries_unwatched(tmp_path):
    db = Database(tmp_path / "x.db")
    db.execute("INSERT INTO libraries(name, kind, root_path) VALUES ('a','movies','x')")
    assert db.one("SELECT watch, auto_optimize FROM libraries") == {"watch": 0, "auto_optimize": 0}
