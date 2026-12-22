"""Radarr and Sonarr against a fake server that answers like their v3 API."""
import json
import os
import shutil
from pathlib import Path

import httpx
import pytest
from conftest import HAVE_ENGINES
from test_e2e import _media, _run_next, _setup

from mediaopt import metadata, pathmap
from mediaopt.integrations import Integrations
from mediaopt.providers.http import ServiceError, clean_url

windows = pytest.mark.skipif(os.name != "nt", reason="Windows paths")


class FakeArr:
    """One address per app: http://radarr.test and http://sonarr.test/sonarr."""

    def __init__(self):
        self.keys = {"radarr": "R-KEY", "sonarr": "S-KEY"}
        self.movies, self.series, self.files, self.episodes = [], [], [], []
        self.roots = {"radarr": ["/movies"], "sonarr": ["/tv"]}
        self.commands, self.requests, self.down = [], [], False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("refused")
        app = request.url.host.split(".")[0]
        if request.headers.get("X-Api-Key") != self.keys[app]:
            return httpx.Response(401, json={"error": "Unauthorized"})
        prefix = "/api/v3/" if app == "radarr" else "/sonarr/api/v3/"
        if not request.url.path.startswith(prefix):
            return httpx.Response(307, headers={"Location": "http://elsewhere.test/"})
        what, series = request.url.path.removeprefix(prefix), int(request.url.params.get("seriesId", 0))
        if what == "command":
            self.commands.append((app, json.loads(request.content)))
            return httpx.Response(201, json={"id": 1})
        return httpx.Response(200, json={
            "system/status": {"appName": app.title(), "version": "5.1"},
            "rootfolder": [{"id": i, "path": p, "accessible": True} for i, p in enumerate(self.roots[app])],
            "movie": self.movies, "series": self.series,
            "episodefile": [f for f in self.files if f["seriesId"] == series],
            "episode": [e for e in self.episodes if e["seriesId"] == series]}[what])


@pytest.fixture
def server(app_env):
    s = FakeArr()
    app_env[0].state.integrations.transport = httpx.MockTransport(s)
    return s


def _connect(client, app="radarr"):
    url, key = {"radarr": ("http://radarr.test", "R-KEY"), "sonarr": ("http://sonarr.test/sonarr/", "S-KEY")}[app]
    r = client.put(f"/api/integrations/{app}", json={"url": url, "key": key})
    assert r.status_code == 200, r.text


def _hook(client, body, app="radarr", password=None):
    password = password or client.post(f"/api/integrations/{app}/webhook-password").json()["password"]
    return client.post(f"/api/webhooks/{app}", json=body, auth=("mediaopt", password))


# ---- paths --------------------------------------------------------------
def test_paths_between_computers():
    maps = [{"remote": "/data", "local": "M:\\Media"}, {"remote": "/data/movies", "local": "N:\\Films"},
            {"remote": "D:\\TV", "local": "\\\\NAS\\TV"}]
    assert pathmap.to_local("/data/movies/A (2020)/a.mkv", maps) == "N:\\Films\\A (2020)\\a.mkv"
    assert pathmap.to_local("/data/tv/a.mkv", maps) == "M:\\Media\\tv\\a.mkv"
    assert pathmap.to_local("d:/tv/Show/a.mkv", maps) == "\\\\NAS\\TV\\Show\\a.mkv"
    assert pathmap.to_remote("n:\\films\\A\\a.mkv", maps) == "/data/movies/A/a.mkv"
    assert pathmap.to_remote("M:\\Other\\a.mkv", maps) == "M:\\Other\\a.mkv"
    for unsafe in ("/data/../x.mkv", "/data/movies/../../x.mkv"):
        assert pathmap.to_local(unsafe, maps) in (None, unsafe if os.name != "nt" else None)
    assert not pathmap.contains("/data/movies", "/data/movies2/a.mkv")
    assert not pathmap.contains("M:\\Media", "M:\\Media2\\a.mkv")


@windows
def test_unmapped_paths_need_the_same_system():
    assert pathmap.to_local("/movies/a.mkv", []) is None
    assert pathmap.to_local("D:\\Movies\\a.mkv", []) == "D:\\Movies\\a.mkv"


@pytest.mark.parametrize("bad", ["radarr:7878", "ftp://x", "http://", "http://u:p@x", "http://x/?apikey=1",
                                 "http://x:abc"])
def test_addresses_checked(bad):
    with pytest.raises(ServiceError):
        clean_url(bad)


# ---- connection -----------------------------------------------------------
def test_connection(app_env, server, safe_credentials):
    app, client = app_env
    assert client.post("/api/integrations/radarr/test").status_code == 400  # not set up
    assert client.put("/api/integrations/radarr", json={"url": "http://radarr.test"}).status_code == 400
    _connect(client)
    assert server.requests == []  # saving contacts nobody
    r = client.post("/api/integrations/radarr/test").json()
    assert r["version"] == "5.1" and r["key_set"] and not r["last_error"]
    # The key stays in the credential store.
    shown = json.dumps([r, client.get("/api/settings").json(), client.get("/api/events").json(),
                        app.state.db.query("SELECT * FROM settings")])
    assert "R-KEY" not in shown and "R-KEY" in safe_credentials.data.values()
    # A saved key never goes to a new address.
    assert client.put("/api/integrations/radarr", json={"url": "http://sonarr.test"}).status_code == 400
    assert client.put("/api/integrations/radarr", json={"url": "http://radarr.test/"}).status_code == 200


def test_connection_problems_are_explained(app_env, server):
    _, client = app_env
    client.put("/api/integrations/radarr", json={"url": "http://radarr.test", "key": "wrong"})
    r = client.post("/api/integrations/radarr/test")
    assert r.status_code == 400 and "refused the key" in r.json()["detail"]
    assert "refused the key" in client.get("/api/integrations/radarr").json()["last_error"]
    server.keys["radarr"] = server.keys["sonarr"] = "K"
    client.put("/api/integrations/radarr", json={"url": "http://sonarr.test/sonarr", "key": "K"})
    assert "belongs to Sonarr" in client.post("/api/integrations/radarr/test").json()["detail"]
    client.put("/api/integrations/radarr", json={"url": "http://sonarr.test", "key": "K"})
    assert "redirect" in client.post("/api/integrations/radarr/test").json()["detail"]
    assert {r.url.host for r in server.requests} == {"radarr.test", "sonarr.test"}  # redirect not followed
    server.down = True
    assert "could not reach" in client.post("/api/integrations/radarr/test").json()["detail"]


def test_remove_forgets_everything(app_env, server, safe_credentials):
    app, client = app_env
    _connect(client)
    client.post("/api/integrations/radarr/webhook-password")
    metadata.save(app.state.db, "radarr", [{"path": "x", "remote_id": 1}])
    r = client.delete("/api/integrations/radarr").json()
    assert (r["url"], r["key_set"], r["webhook_set"], r["names"]) == (None, False, False, 0)
    assert safe_credentials.data == {}


def test_root_folder_becomes_a_library(app_env, server, tmp_path):
    _, client = app_env
    _connect(client)
    local = tmp_path / "Films"
    local.mkdir()
    url = "/api/integrations/radarr/folders"
    before = client.get(url).json()
    assert before[0]["remote"] == "/movies" and before[0]["library"] is None
    assert client.post(url, json={"remote": "/movies", "local": str(tmp_path / "no"), "add_library": True}
                       ).status_code == 400
    assert client.get("/api/libraries").json() == []
    lib = client.post(url, json={"remote": "/movies", "local": str(local), "add_library": True}).json()["library"]
    assert (lib["name"], lib["kind"], lib["protection_mode"], lib["watch"], lib["auto_optimize"]) == \
        ("movies", "movies", "manual_approval", 0, 0)
    assert client.get(url).json() == [{"remote": "/movies", "local": str(local), "library": "movies"}]


# ---- names ----------------------------------------------------------------
@pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
def test_names_replace_guesses(app_env, library, server):
    app, client, lib = _setup(app_env, library, kind="tv", sub="TV")
    db = app.state.db
    m = db.one("SELECT * FROM media_files WHERE season IS NOT NULL ORDER BY path LIMIT 1")
    show = Path(m["path"]).relative_to(library / "TV").parts[0]
    rel = Path(m["path"]).relative_to(library / "TV").as_posix()
    server.series = [{"id": 7, "title": "The Real Name", "year": 2011, "path": f"/tv/{show}"},
                     {"id": 8, "title": "Not here", "year": 2000, "path": "/elsewhere/x"}]
    server.files = [{"id": 70, "seriesId": 7, "path": f"/tv/{rel}"}]
    server.episodes = [{"id": n, "seriesId": 7, "episodeFileId": f, "seasonNumber": 3, "episodeNumber": n, "title": t}
                       for n, f, t in ((5, 70, "B"), (4, 70, "A"), (6, 0, "C"))]
    _connect(client, "sonarr")
    client.post("/api/integrations/sonarr/folders", json={"remote": "/tv", "local": str(library / "TV")})
    assert client.post("/api/integrations/sonarr/names").json()["changed"] >= 1
    got = db.one("SELECT * FROM media_files WHERE id=?", (m["id"],))
    assert (got["series"], got["season"], got["episode"], got["title"], got["year"]) == \
        ("The Real Name", 3, 4, "A", 2011)
    assert not any(r.url.params.get("seriesId") == "8" for r in server.requests)  # outside the libraries
    # A later change to the file keeps the name.
    os.utime(m["path"], (1, 1))
    app.state.scanner.scan(lib)
    assert db.one("SELECT series s FROM media_files WHERE id=?", (m["id"],))["s"] == "The Real Name"


# ---- webhook ----------------------------------------------------------------
def test_webhook_needs_the_password(app_env, server):
    _, client = app_env
    body = {"eventType": "Test", "movie": {"id": 1, "title": "Test Title", "folderPath": "C:\\testpath"}}
    assert client.post("/api/webhooks/radarr", json=body).status_code == 401
    assert client.post("/api/webhooks/radarr", json=body, auth=("mediaopt", "")).status_code == 401
    old = client.post("/api/integrations/radarr/webhook-password").json()["password"]
    assert client.post("/api/webhooks/radarr", json=body, auth=("x", old + "x")).status_code == 401
    assert client.post("/api/webhooks/sonarr", json=body, auth=("x", old)).status_code == 401
    assert client.post("/api/webhooks/radarr", json=body, headers={"Authorization": "Basic %%"}).status_code == 401
    assert _hook(client, body, password=old).json() == {"event": "Test", "accepted": []}
    assert client.get("/api/integrations/radarr").json()["webhook_last"]["event"] == "Test"
    client.post("/api/integrations/radarr/webhook-password")
    assert _hook(client, body, password=old).status_code == 401


@pytest.mark.parametrize("body", [{}, {"eventType": 5}, {"eventType": "Download"}, {"eventType": "Grab", "movie": {}},
                                  {"eventType": "Download", "movieFile": "x", "movie": [], "episodeFiles": {}},
                                  {"eventType": "Download", "movieFile": {"path": 3}, "movie": {"folderPath": 1}}])
def test_odd_webhook_messages_are_harmless(app_env, body):
    r = _hook(app_env[1], body)
    assert r.status_code == 200 and r.json()["accepted"] == []


@pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
def test_import_message_queues_the_file(app_env, library, server):
    app, client, lib = _setup(app_env, library, auto_optimize=True)  # not watched
    now = [0.0]
    w = app.state.watcher
    w._clock = lambda: now[0]
    client.post("/api/integrations/radarr/folders", json={"remote": "/movies", "local": str(library / "Movies")})
    folder = library / "Movies" / "nf.2024.x264-GRP"
    folder.mkdir()
    shutil.copyfile(library / "Movies" / "Test Movie (2020)" / "Test Movie (2020).mkv", folder / "nf.mkv")
    body = {"eventType": "Download", "isUpgrade": False,
            "movie": {"id": 42, "title": "New Film", "year": 2024, "folderPath": "/movies/nf.2024.x264-GRP"},
            "movieFile": {"id": 1, "relativePath": "nf.mkv", "path": "/movies/nf.2024.x264-GRP/nf.mkv"}}
    assert _hook(client, body).json()["accepted"] == ["nf.mkv"]
    assert _hook(client, body).json()["accepted"] == ["nf.mkv"]  # sent twice
    w.tick()
    now[0] += 121
    w.tick()
    jobs = client.get("/api/queue").json()
    assert [(j["title"], j["status"]) for j in jobs] == [("New Film", "queued")]
    assert metadata.owners(app.state.db, str(folder / "nf.mkv")) == {("radarr", 42)}


def test_import_outside_the_libraries_is_refused(app_env, server, tmp_path):
    app, client = app_env
    (tmp_path / "in").mkdir()
    (tmp_path / "secret.mkv").write_bytes(b"x")
    client.post("/api/libraries", json={"name": "a", "kind": "movies", "root_path": str(tmp_path / "in")})
    client.post("/api/integrations/radarr/folders", json={"remote": "/m", "local": str(tmp_path / "in")})
    for path in (str(tmp_path / "secret.mkv"), "/m/../secret.mkv", "/m/gone.mkv", "/other/x.mkv"):
        r = _hook(client, {"eventType": "Download", "movieFile": {"path": path}})
        assert r.json()["accepted"] == [], path
    assert app.state.watcher.pending() == []
    assert len([e for e in client.get("/api/events").json() if e["level"] == "warning"]) == 4


# ---- after a replacement -------------------------------------------------------
@pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
def test_radarr_is_asked_to_rescan_after_a_replacement(app_env, library, server):
    app, client, _ = _setup(app_env, library)
    hub = app.state.integrations
    now = [0.0]
    hub._clock = lambda: now[0]
    hub._next_sync = {"radarr": 1e9, "sonarr": 1e9}
    _connect(client)
    m = _media(client, "Test Movie")
    metadata.save(app.state.db, "radarr", [{"path": metadata.folder_key(os.path.dirname(m["path"])), "remote_id": 9}])
    client.post("/api/queue", json={"media_ids": [m["id"]]})
    j = _run_next(app)
    server.down = True  # a server that is off must not disturb the conversion
    assert client.post(f"/api/jobs/{j['id']}/approve").status_code == 200
    assert client.get(f"/api/jobs/{j['id']}").json()["status"] == "completed"
    hub.tick()
    assert server.requests == []
    now[0] += 31
    hub.tick()
    assert server.commands == [] and len(server.requests) == 1
    server.down = False
    now[0] += 61
    hub.tick()
    hub.tick()
    assert server.commands == [("radarr", {"name": "RescanMovie", "movieId": 9})]


def test_one_message_for_a_whole_season(app_env, server, tmp_path):
    app, client = app_env
    _connect(client, "sonarr")
    now = [0.0]
    hub = Integrations(app.state.db, app.state.watcher, httpx.MockTransport(server), lambda: now[0])
    hub._next_sync = {"radarr": 1e9, "sonarr": 1e9}
    metadata.save(app.state.db, "sonarr", [{"path": metadata.folder_key(str(tmp_path / "Show")), "remote_id": 3}])
    for n in range(8):
        hub.replaced(str(tmp_path / "Show" / "Season 01" / f"e{n}.mkv"))
    hub.replaced(str(tmp_path / "Unknown" / "x.mkv"))
    now[0] = 31
    hub.tick()
    assert server.commands == [("sonarr", {"name": "RescanSeries", "seriesId": 3})]


def test_network_drive_and_its_share_are_the_same_folder():
    """A TV library added as \\\\server\\share\\Media\\Shows still matches a Plex folder mapped to M:\\Media\\Shows."""
    from mediaopt import pathmap
    maps = [{"remote": "H:\\Media\\Shows", "local": "M:\\Media\\Shows"}]
    video = "\\\\Desktop-x\\h\\Media\\Shows\\Show\\Season 1\\e01.mkv"
    try:
        assert pathmap.to_remote(video, maps) == video  # not known yet
        pathmap.same_drives({"M": "\\\\Desktop-x\\h"})
        assert pathmap.to_remote(video, maps) == "H:\\Media\\Shows\\Show\\Season 1\\e01.mkv"
        assert pathmap.contains("M:\\Media", video) and pathmap.contains("\\\\DESKTOP-X\\H\\Media", "M:\\Media\\x")
        assert not pathmap.contains("M:\\Media", "\\\\Desktop-x\\other\\Media\\x")
    finally:
        pathmap.same_drives({})
