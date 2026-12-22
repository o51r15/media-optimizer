"""Plex and Jellyfin against fake servers, pausing while someone watches, and processing settings."""
import json
import os
import threading
import time

import httpx
import pytest
from conftest import HAVE_ENGINES
from test_e2e import _media, _setup

from mediaopt.worker import WorkerPool


class Fake:
    def __init__(self):
        self.sessions, self.calls, self.roots, self.down = [], [], ["/data/Movies"], False

    def __call__(self, r: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused")
        plex, path = r.url.host == "plex.test", r.url.path
        self.calls.append((r.method, path, dict(r.url.params), json.loads(r.content or b"null")))
        if path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"version": "1.40"}})
        key = r.headers.get("X-Plex-Token" if plex else "Authorization")
        if key != ("P" if plex else 'MediaBrowser Token="J"'):
            return httpx.Response(401, text="<html>")
        locations = [{"id": i, "path": p} for i, p in enumerate(self.roots)]
        answers = {
            "/library/sections/all": {"MediaContainer": {"Directory": [
                {"key": "1", "type": "movie", "Location": locations},
                {"key": "3", "type": "artist", "Location": [{"id": 9, "path": "/data/Music"}]}]}},
            "/status/sessions": {"MediaContainer": {"size": len(self.sessions), "Metadata": self.sessions}},
            "/System/Info": {"Version": "12.4.0", "ProductName": "Jellyfin Server"},
            "/Library/VirtualFolders": [{"Name": "Movies", "CollectionType": "movies", "Locations": self.roots},
                                        {"Name": "Music", "CollectionType": "music", "Locations": ["/data/Music"]}],
            "/Sessions": self.sessions}
        return httpx.Response(200, json=answers[path]) if path in answers else httpx.Response(204)

    def sent(self):
        return [c for c in self.calls if c[0] == "POST" or c[1].endswith("/refresh")]


@pytest.fixture
def server(app_env):
    f = Fake()
    hub = app_env[0].state.integrations
    hub.transport = httpx.MockTransport(f)
    hub._next_sync = {"radarr": 1e18, "sonarr": 1e18}
    return f


def _connect(client, *apps):
    for app in apps:
        r = client.put(f"/api/integrations/{app}", json={"url": f"http://{app}.test", "key": app[0].upper()})
        assert r.status_code == 200


def test_connection_checks_the_key(app_env, server):
    _, client = app_env
    _connect(client, "plex", "jellyfin")
    assert client.post("/api/integrations/plex/test").json()["version"] == "1.40"
    assert client.post("/api/integrations/jellyfin/test").json()["version"] == "12.4.0"
    for app in ("plex", "jellyfin"):
        client.put(f"/api/integrations/{app}", json={"url": f"http://{app}.test", "key": "wrong"})
        assert "refused the key" in client.post(f"/api/integrations/{app}/test").json()["detail"]
    assert client.post("/api/webhooks/plex", json={}).status_code == 422  # only Radarr and Sonarr send messages


def test_replaced_file_refreshes_its_folder(app_env, server, tmp_path):
    app, client = app_env
    _connect(client, "plex", "jellyfin")
    for a in ("plex", "jellyfin"):
        assert client.get(f"/api/integrations/{a}/folders").json()[0]["remote"] == "/data/Movies"
        client.post(f"/api/integrations/{a}/folders", json={"remote": "/data/Movies", "local": str(tmp_path)})
    hub = app.state.integrations
    now = [0.0]
    hub._clock = lambda: now[0]
    for name in ("a.mkv", "b.mkv"):
        hub.replaced(str(tmp_path / "Film (2020)" / name))
    now[0] = 31
    server.calls.clear()
    hub.tick()
    assert sorted(server.sent()) == sorted([
        ("GET", "/library/sections/1/refresh", {"path": "/data/Movies/Film (2020)"}, None),
        ("POST", "/Library/Media/Updated", {},
         {"Updates": [{"Path": "/data/Movies/Film (2020)", "UpdateType": "Modified"}]})])


def test_uncovered_folder_is_reported_not_repeated(app_env, server, tmp_path):
    app, client = app_env
    _connect(client, "plex")
    hub = app.state.integrations
    now = [0.0]
    hub._clock = lambda: now[0]
    hub.replaced(str(tmp_path / "x.mkv"))
    now[0] = 31
    hub.tick()
    assert server.sent() == [] and hub._todo == {}
    assert any("no Plex library covers" in e["message"] for e in client.get("/api/events").json())


class PlexElsewhere:
    """Plex on another computer, which knows the same folders by other names."""

    def __init__(self, files, folders):
        self.files, self.folders, self.calls = files, folders, []  # {path there: size}

    def __call__(self, r: httpx.Request) -> httpx.Response:
        path, q = r.url.path, dict(r.url.params)
        self.calls.append((r.method, path, q))
        if path == "/library/sections/all":
            return httpx.Response(200, json={"MediaContainer": {"Directory": [
                {"key": str(i), "type": kind, "Location": [{"path": p}]} for i, (p, kind) in enumerate(self.folders)]}})
        if path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"version": "1.43"}})
        if path.endswith("/all"):
            root = self.folders[int(path.split("/")[3])][0]
            start = int(q["X-Plex-Container-Start"])
            own = [(n, f) for n, f in enumerate(self.files) if f.startswith(root)]
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [
                {"ratingKey": str(n), "Media": [{"Part": [{"id": n, "file": f, "size": self.files[f]}]}]}
                for n, f in own[start:start + int(q["X-Plex-Container-Size"])]]}})
        return httpx.Response(200, json={"MediaContainer": {}})


@pytest.fixture
def elsewhere(app_env, tmp_path):
    """Three films in Media/Movies here, which are in H:/Media/Movies for Plex. H: does not have them here."""
    app, client = app_env
    movies, shows = tmp_path / "Media" / "Movies", tmp_path / "Media" / "Shows"
    shows.mkdir(parents=True)
    lib = app.state.db.execute("INSERT INTO libraries(name, kind, root_path, profile) VALUES ('Movies', 'movies', ?, "
                               "'balanced')", (str(movies),)).lastrowid
    there = {}
    for n, name in enumerate(("One (2001)", "Two (2002)", "Three (2003)")):
        f = movies / name / "film.mkv"
        f.parent.mkdir(parents=True)
        f.write_bytes(b"x")
        app.state.db.execute("INSERT INTO media_files(library_id, path, rel_path, size_bytes, mtime_ns, title) "
                             "VALUES (?,?,?,?,1,?)", (lib, str(f), f"{name}/film.mkv", 1000 + n, name))
        there[rf"H:\Media\Movies\{name}\film.mkv"] = 1000 + n
    plex = PlexElsewhere(there, [(r"H:\Media\Shows", "show"), (r"H:\Media\Movies", "movie")])
    hub = app.state.integrations
    hub.transport, hub._next_sync = httpx.MockTransport(plex), {"radarr": 1e18, "sonarr": 1e18}
    client.put("/api/integrations/plex", json={"url": "http://plex.test", "key": "P"})
    return app, client, plex, movies, shows


def _mappings(client):
    return {m["remote"]: m["local"] for m in client.get("/api/integrations/plex").json()["mappings"]}


def test_plex_folders_are_matched_by_their_files(elsewhere):
    _, client, plex, movies, shows = elsewhere
    assert client.post("/api/integrations/plex/test").json()["version"] == "1.43"
    # no file says where the shows are, but the folder next to the films does
    assert _mappings(client) == {r"H:\Media\Movies": str(movies), r"H:\Media\Shows": str(shows)}
    folders = {f["remote"]: (f["local"], f["library"]) for f in client.get("/api/integrations/plex/folders").json()}
    assert folders[r"H:\Media\Movies"] == (str(movies), "Movies")
    assert all(method == "GET" for method, _, _ in plex.calls)


def test_a_folder_chosen_by_hand_stays(elsewhere, tmp_path):
    _, client, _, movies, _ = elsewhere
    url = "/api/integrations/plex/folders"
    client.post(url, json={"remote": r"H:\Media\Movies", "local": str(tmp_path)})
    client.post("/api/integrations/plex/test")
    assert _mappings(client)[r"H:\Media\Movies"] == str(tmp_path)


def test_two_folders_cannot_be_the_same_one_here(elsewhere):
    """A user matched both H:\\Media\\Shows and H:\\Media\\Movies to their movies, and no film was found."""
    app, client, plex, movies, shows = elsewhere
    url, hub = "/api/integrations/plex/folders", app.state.integrations
    assert client.post(url, json={"remote": r"H:\Media\Shows", "local": str(movies)}).status_code == 200
    r = client.post(url, json={"remote": r"H:\Media\Movies", "local": str(movies).upper()})
    assert r.status_code == 400 and r"already H:\Media\Shows" in r.json()["detail"]
    hub._update("plex", mappings=[{"remote": x, "local": str(movies)} for x in (r"H:\Media\Shows", r"H:\Media\Movies")])
    m = app.state.db.one("SELECT * FROM media_files WHERE title LIKE 'Two%'")  # saved by an older version
    r = client.post(f"/api/media/{m['id']}/subtitles/search", json={"language": "eng", "source": "plex"}).json()
    assert r["problems"] == []
    assert client.post(url, json={"remote": r"H:\Media\Shows", "local": str(shows)}).status_code == 200


def test_other_files_match_nothing(elsewhere):
    _, client, plex, _, _ = elsewhere
    plex.files = {r"H:\Media\Movies\One (2001)\film.mkv": 5, r"H:\Media\Movies\Other\film.mkv": 1000}
    assert client.post("/api/integrations/plex/test").status_code == 200
    assert _mappings(client) == {}
    assert [f["local"] for f in client.get("/api/integrations/plex/folders").json()] == [None, None]


def test_subtitle_search_and_refresh_match_by_themselves(elsewhere):
    app, client, plex, movies, _ = elsewhere
    m = app.state.db.one("SELECT * FROM media_files WHERE title LIKE 'Two%'")
    search = lambda: client.post(f"/api/media/{m['id']}/subtitles/search",  # noqa: E731
                                 json={"language": "eng", "source": "plex"}).json()["problems"]
    files, plex.files = plex.files, {}
    said = search()[0]["message"]
    assert r"H:\Media\Movies" in said and "Two (2002)" in said  # both places are named
    plex.files = files
    assert search() == [] and _mappings(client)[r"H:\Media\Movies"] == str(movies)
    del plex.files[r"H:\Media\Movies\Two (2002)\film.mkv"]
    assert "does not list H:" in str(search())

    client.delete("/api/integrations/plex")
    client.put("/api/integrations/plex", json={"url": "http://plex.test", "key": "P"})
    assert _mappings(client) == {}
    assert app.state.integrations._send(("plex", str(movies / "One (2001)")))
    assert ("GET", "/library/sections/1/refresh", {"path": r"H:\Media\Movies\One (2001)"}) in plex.calls


def _plex(state="playing", kind="movie"):
    return {"type": kind, "Player": {"state": state}}


def _jelly(paused=False, kind="Video"):
    return {"NowPlayingItem": {"MediaType": kind}, "PlayState": {"IsPaused": paused}}


@pytest.mark.parametrize("app,sessions,held", [
    ("plex", [_plex()], True), ("plex", [_plex("buffering")], True), ("plex", [_plex("paused")], False),
    ("plex", [_plex(kind="track")], False), ("plex", [], False),
    ("jellyfin", [_jelly(), {}], True), ("jellyfin", [_jelly(True)], False),
    ("jellyfin", [_jelly(kind="Audio")], False),
    ("jellyfin", [{"UserName": "idle"}], False)])
def test_hold_while_watching(app_env, server, app, sessions, held):
    a, client = app_env
    hub, pool = a.state.integrations, a.state.pool
    now = [0.0]
    hub._clock = lambda: now[0]
    _connect(client, app)
    server.sessions = sessions
    hub.tick()
    assert pool.held is None and server.calls == []  # off by default: nobody is asked
    client.put("/api/settings/pause_while_streaming", json={"value": True})
    now[0] += 21
    hub.tick()
    assert bool(pool.held) == held
    assert client.get("/api/system/status").json()["held"] == pool.held
    server.down = True  # an unreachable server must not block conversions for ever
    now[0] += 21
    hub.tick()
    assert pool.held is None


@pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
def test_running_encode_freezes_and_continues(app_env, library):
    app, client, _ = _setup(app_env, library)
    pool, m = app.state.pool, _media(client, "Test Movie")
    from mediaopt import jobs
    client.post("/api/queue", json={"media_ids": [m["id"]]})
    job = jobs.claim_next(app.state.db, "cpu", lambda j: True)
    pool.hold("a test")  # held before HandBrake starts: it starts frozen
    t = threading.Thread(target=pool.run_job, args=(job,))
    t.start()
    end = time.time() + 60
    while not pool._encoders and time.time() < end:
        time.sleep(0.05)
    out = client.get(f"/api/jobs/{job['id']}").json()["output_path"]
    time.sleep(4)
    assert t.is_alive() and (not os.path.exists(out) or os.path.getsize(out) == 0)
    assert client.get(f"/api/jobs/{job['id']}").json()["status"] == "converting"
    pool.hold(None)
    t.join(60)
    assert client.get(f"/api/jobs/{job['id']}").json()["status"] == "review_required"
    assert pool._encoders == {}


@pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
def test_frozen_encode_can_be_cancelled(app_env, library):
    app, client, _ = _setup(app_env, library)
    pool, m = app.state.pool, _media(client, "Test Movie")
    pool.startup_recovery()
    pool._running = True
    client.put("/api/settings/gpu_workers", json={"value": 0})
    client.post("/api/queue", json={"media_ids": [m["id"]]})
    end = time.time() + 60
    while not pool._encoders and time.time() < end:
        time.sleep(0.02)
    pool.hold("a test")
    job = client.get("/api/queue").json()[0]
    assert client.post(f"/api/jobs/{job['id']}/cancel").status_code == 200
    while client.get(f"/api/jobs/{job['id']}").json()["status"] != "cancelled" and time.time() < end:
        time.sleep(0.1)
    assert client.get(f"/api/jobs/{job['id']}").json()["status"] == "cancelled"
    assert os.path.exists(m["path"])


def test_worker_counts_apply_at_once(app_env):
    app, client = app_env
    pool: WorkerPool = app.state.pool
    pool.hb = None  # idle workers
    assert client.put("/api/settings/cpu_workers", json={"value": 2}).status_code == 200
    assert pool._threads == []  # processing is off in this copy
    pool._running = True

    def count(n):
        end = time.time() + 10
        while len(pool._threads) != n and time.time() < end:
            time.sleep(0.1)
        return len(pool._threads) == n
    client.put("/api/settings/gpu_workers", json={"value": 0})
    assert count(2)
    client.put("/api/settings/cpu_workers", json={"value": 3})
    assert count(3)
    client.put("/api/settings/cpu_workers", json={"value": 1})
    assert count(1)


@pytest.mark.parametrize("key,good,bad", [
    ("cpu_workers", [0, 8], [-1, 9, "2", 1.5, True, None]),
    ("processing_window", [None, {"start": "23:00", "end": "07:00"}],
     ["23:00", {"start": "23:00"}, {"start": "7:00", "end": "08:00"}, {"start": "24:00", "end": "08:00"},
      {"start": "08:00", "end": "08:00"}, {"start": 1, "end": 2}]),
    ("decode_check", ["full", "sample"], ["none", None, ["full"]]),
    ("pause_while_streaming", [True, False], [1, "yes", None])])
def test_settings_are_checked(app_env, key, good, bad):
    _, client = app_env
    for value in good:
        assert client.put(f"/api/settings/{key}", json={"value": value}).status_code == 200, value
        assert client.get("/api/settings").json()[key] == value
    for value in bad:
        assert client.put(f"/api/settings/{key}", json={"value": value}).status_code == 400, value
    assert client.get("/api/settings").json()[key] == good[-1]


@pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
def test_hardware_test_makes_its_own_clip(app_env, monkeypatch):
    app, client = app_env
    seen = []
    app.state.pool.hb.encoders = ["x264", "nvenc_h265_10bit", "qsv_h265_10bit"]

    def fake(exe, encoder, sample, workdir):
        seen.append(os.path.getsize(sample))
        return encoder.startswith("nvenc")
    monkeypatch.setattr("mediaopt.engines.handbrake.test_encoder", fake)
    r = client.post("/api/system/hardware-test").json()
    assert r["verified"] == ["nvenc_h265_10bit"] and len(seen) == 2 and min(seen) > 1000
    assert not [f for f in app.state.pool.work_dir.iterdir() if f.is_file()]
