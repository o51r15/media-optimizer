"""Finding subtitles by hand, and choosing which tracks to keep. All sites, and Plex, are fakes."""
import base64
import hashlib
import io
import json
import os
import zipfile
from pathlib import Path

import httpx
import pytest
from conftest import HAVE_ENGINES
from test_e2e import _media, _run_next, _setup
from test_opensubtitles import Site, _provider
from test_synced_tracks import _expected

from mediaopt import opener, tracks
from mediaopt.engines import subsync
from mediaopt.engines.ffprobe import SubtitleTrack, probe
from mediaopt.engines.subsync import load_subs
from mediaopt.providers import base

needs_engines = pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")


def _zip(**files) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in files.items():
            z.writestr(name.replace("__", "."), data)
    return out.getvalue()


class SubSourceSite:
    """Answers as the official documentation shows."""

    def __init__(self):
        self.movies, self.subs, self.files, self.calls, self.fail = [], [], {}, [], []

    def movie(self, number, title, year=2024, **kw):
        self.movies.append({"movieId": number, "title": title, "alternateTitle": None, "releaseYear": year, **kw})

    def sub(self, number, data=b"", release=("Movie.2024.1080p.BluRay-GRP",), **kw):
        self.subs.append({"subtitleId": number, "language": "english", "releaseInfo": list(release), "files": 1,
                          "hearingImpaired": False, "foreignParts": False, "downloads": 5,
                          "rating": {"good": 1, "bad": 1, "total": 2}, **kw})
        self.files[number] = data

    def __call__(self, r: httpx.Request) -> httpx.Response:
        assert r.url.host == "api.subsource.net" and r.headers["x-api-key"]
        path = r.url.path.removeprefix("/api/v1")
        self.calls.append((path, dict(r.url.params)))
        if self.fail:
            return self.fail.pop(0)
        if r.headers["x-api-key"] != "good-key":
            return httpx.Response(401, json={"success": False})
        if path == "/movies/search":
            return httpx.Response(200, json={"success": True, "data": self.movies})
        if path == "/subtitles":
            return httpx.Response(200, json={"success": True, "data": self.subs})
        return httpx.Response(200, content=self.files[int(path.split("/")[2])])


class PlexServer:
    """One film. A subtitle that is asked for shows up after a moment, switched on."""

    def __init__(self, file, text):
        self.file, self.text, self.calls, self.lost, self.stuck, self.gone = file, text, [], False, False, False
        self.streams = [{"id": 7, "streamType": 3, "codec": "pgs", "selected": True}]
        self.found = [{"key": "/library/streams/x?url=1", "codec": "srt", "title": "Movie.BluRay", "score": 90,
                       "languageCode": "eng", "hearingImpaired": False},
                      {"key": "/picture", "codec": "vobsub", "title": "Pictures", "languageCode": "eng"}]
        self.waiting = None

    def selected(self):
        return [s["id"] for s in self.streams if s.get("selected")]

    def __call__(self, r: httpx.Request) -> httpx.Response:
        path, q = r.url.path, dict(r.url.params)
        self.calls.append((r.method, path, q))

        def answer(**c):
            return httpx.Response(200, json={"MediaContainer": c})
        if path == "/library/sections/all":
            root = str(Path(self.file).parents[1])
            return answer(Directory=[{"key": "1", "type": "movie", "Location": [{"path": root}]}])
        part = {"id": 70, "file": self.file, "Stream": self.streams}
        if path == "/library/sections/1/all":
            film = {"ratingKey": "5", "Media": [{"Part": [part]}]}
            return answer(Metadata=[] if "title" in q else [film])  # Plex may know it under another title
        if path == "/library/metadata/5/subtitles":
            if r.method == "PUT":
                self.waiting = None if self.lost else q["key"]
                return httpx.Response(200)
            assert q["language"] == "en"
            return answer(Stream=self.found)
        if path == "/library/metadata/5":
            if self.waiting:
                for s in self.streams:
                    s.pop("selected", None)
                self.streams.append({"id": 8, "streamType": 3, "codec": "srt", "key": "/library/streams/8",
                                     "sourceKey": self.waiting, "selected": True})
                self.waiting = None
            return answer(Metadata=[{"Media": [{"Part": [part]}]}])
        if path == "/library/streams/8.srt":
            return httpx.Response(200, text=self.text)
        if path == "/library/parts/70":
            if self.stuck:
                return httpx.Response(500)
            for s in self.streams:
                s["selected"] = s["id"] == int(q["subtitleStreamID"])
            return httpx.Response(200)
        if (r.method, path) == ("DELETE", "/library/streams/8"):
            self.streams = [s for s in self.streams if s["id"] != 8]
            return httpx.Response(404 if self.gone else 200)
        if path == "/library/sections/1/refresh":
            return httpx.Response(200)
        return httpx.Response(404)


# ---- SubSource ------------------------------------------------------------------
@pytest.fixture
def sub(app_env, tmp_path):
    site = SubSourceSite()
    p = app_env[0].state.pool.subsource
    p._http, p._sleep = httpx.Client(transport=httpx.MockTransport(site)), lambda s: None
    p.set_key("good-key")
    return site, p


def _q(path="C:/M/Movie (2024) [Bluray-1080p]-GRP.mkv", **kw):
    return base.Query(**{"path": path, "language": "eng", "title": "Movie", "year": 2024, **kw})


def test_subsource_picks_the_film_and_text_files_only(sub):
    site, p = sub
    site.movie(1, "Another Movie")
    site.movie(2, "Movie", 1999)
    site.movie(3, "Movie")
    site.sub(10, _zip(a__idx=b"x", a__sub=b"x"))
    site.sub(11, _zip(a__srt="1\n00:00:01,000 --> 00:00:02,000\nHi\n", readme__txt=b"x"), downloads=1)
    site.sub(12, language="french")
    site.sub(13, files=2)
    site.sub(14, hearingImpaired=True)
    site.sub(15, release=["Movie.WEB"], downloads=99)
    found = list(p.search(_q()))
    assert [c.file_id for c in found] == [10, 11, 15]  # the release that fits the file first
    assert site.calls[1][1]["movieId"] == "3" and site.calls[1][1]["language"] == "english"
    with pytest.raises(base.UnusableFile, match="no text subtitle"):
        p.download(found[0])
    assert "Hi" in p.download(found[1]).read_text(encoding="utf-8")
    n = len(site.calls)
    p.download(found[1])
    assert len(site.calls) == n  # kept, so not asked for again
    assert [c.file_id for c in p.search(_q(hearing_impaired=True)) if c.hearing_impaired] == [14]


def test_subsource_uses_ids_and_odd_language_names(sub):
    site, p = sub
    site.movie(4, "Completely Different Title", imdbId="tt0012345")
    site.sub(20, language="brazillian_portuguese")
    site.sub(21, language="english")
    q = _q("C:/M/Movie {imdb-tt0012345}/Movie.mkv", language="por")
    assert [c.file_id for c in p.search(q)] == [20]
    assert site.calls[0][1]["imdb"] == "tt0012345" and "language" not in site.calls[1][1]


def test_subsource_episode_from_a_season_pack(sub):
    site, p = sub
    site.movie(5, "Show", season=2)
    site.movie(6, "Show", season=1)
    line = "1\n00:00:01,000 --> 00:00:02,000\n{}\n"
    site.sub(30, _zip(**{"Show__S02E01__srt": line.format("one"), "Show__S02E11__srt": line.format("eleven")}),
             release=["Show.S02.Complete"], files=2)
    site.sub(31, release=["Show.S02E03.WEB"])
    q = _q("C:/T/Show/Show S02E01.mkv", kind="tv", series="Show", season=2, episode=1, title=None)
    found = list(p.search(q))
    assert [c.file_id for c in found] == [30] and site.calls[1][1]["movieId"] == "5"
    assert "one" in p.download(found[0]).read_text()


def test_subsource_old_encodings_become_utf8(sub):
    site, p = sub
    site.movie(3, "Movie")
    text = "1\r\n00:00:01,000 --> 00:00:02,000\r\nПривет\r\n"
    site.sub(40, _zip(a__srt=text.encode("cp1251")), language="russian")
    assert "Привет" in p.download(next(p.search(_q(language="rus")))).read_text(encoding="utf-8")


def test_subsource_key_is_checked_and_never_shown(app_env, sub):
    app, client = app_env
    site, p = sub
    url = "/api/integrations/subsource"
    assert client.put(url, json={"key": "bad-key"}).json()["ready"] and not site.calls
    r = client.post(url + "/check")
    assert r.status_code == 400 and "refused the key" in r.json()["detail"]
    assert client.get(url).json() == {"key_set": True, "refused": True, "ready": False, "error": None}
    assert "bad-key" not in "\n".join(app.state.db._conn.iterdump()) + client.get("/api/settings").text
    client.put(url, json={"key": "good-key"})
    site.fail = [httpx.Response(429)]
    assert client.post(url + "/check").json()["ready"] and len(site.calls) == 3  # waited and asked once more
    site.fail = [httpx.Response(302, headers={"location": "https://elsewhere.test/"})]
    assert "HTTP 302" in client.post(url + "/check").json()["detail"]  # the key is not sent on
    assert client.delete(url).json()["key_set"] is False


# ---- sources --------------------------------------------------------------------
def test_order_and_switching_off(app_env, sub):
    app, client = app_env
    url = "/api/subtitle-sources"
    assert [(s["id"], s["ready"]) for s in client.get(url).json()] == [
        ("plex", False), ("opensubtitles", False), ("subsource", True)]
    body = [{"id": "subsource", "enabled": False}, {"id": "plex", "enabled": True}]
    assert client.put(url, json=body).status_code == 400
    body.append({"id": "opensubtitles", "enabled": True})
    assert [s["id"] for s in client.put(url, json=body).json()] == ["subsource", "plex", "opensubtitles"]
    assert app.state.pool.subtitle_sources() == []


def test_release_names():
    ours = "C:/M/Film (2018) [Bluray-1080p][x264]-GRP.mkv"
    good, web, cut = "Film.2018.1080p.BluRay.x264-GRP", "Film.2018.WEB-DL", "Film.2018.Extended.1080p.BluRay-GRP"
    assert base.release_score(ours, good) > base.release_score(ours, cut) > base.release_score(ours, web)


def test_order_and_other_languages():
    q = base.Query(r"M:\Movies\The Glass Meridian 2010 1080p Remux AVC-playBD.mkv", "eng", title="The Glass Meridian")
    names = [("The.Book.of.Eli.2010.German.EAC3.DL.1080p.BluRay-X", 9000), ("The.Book.of.Eli.2010.WEB-DL", 5384),
             ("The.Book.of.Eli.2010.1080p.BluRay-A", 12), ("The.Book.of.Eli.2010.1080p.BluRay-B", 2870)]
    found = [base.Candidate(n, r, False, True, score, 0.0) for n, (r, score) in enumerate(names)]
    order = base.best_first(found, q)
    assert [c.downloads for c in order] == [2870, 12, 5384, 9000]
    assert base.matching(order, q) == [True, True, False, False]
    assert base.other_language(q, names[0][0]) == "deu" and base.other_language(q, names[1][0]) is None
    assert base.other_language(base.Query("x.mkv", "deu"), names[0][0]) is None
    assert base.other_language(base.Query("x.mkv", "eng", title="The Italian Job"), "The.Italian.Job.1080p") is None
    assert base.other_language(base.Query("x.mkv", "eng"), "Film.German.English.DL.1080p") is None
    assert base.matching([base.Candidate(1, "Film", False, True, 5, 0.0)], q) == [False] and base.matching([], q) == []


# ---- finding and adding, with the real sync check ---------------------------------
def _films(app_env, library, **lib):
    folder = library / "Subtitles" / "Late Subs (2024)"
    late = folder / "Late Subs (2024).en.srt"
    wrong = next((library / "Subtitles" / "Wrong Subs (2024)").glob("*.srt"))
    texts = {"late": late.read_text(encoding="utf-8"), "wrong": wrong.read_text(encoding="utf-8")}
    late.unlink()
    app, client, _ = _setup(app_env, library, sub="Subtitles", min_savings_pct=0, **lib)
    return app, client, _media(client, "Late Subs"), texts


def _hashes(folder):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in Path(folder).iterdir()}


def _get(app, client, m, **body):
    r = client.post(f"/api/media/{m['id']}/subtitles/add", json={"language": "eng", **body})
    assert r.status_code == 200, r.text
    assert app.state.subs.run_next()
    return next(s for s in client.get(f"/api/media/{m['id']}/subtitles").json() if s["id"] == r.json()["id"])


@needs_engines
def test_choose_one_and_fall_back_to_the_next(app_env, library, sub, monkeypatch):
    app, client, m, texts = _films(app_env, library)
    site, _ = sub
    folder = Path(m["path"]).parent
    before = _hashes(folder)
    url = f"/api/media/{m['id']}/subtitles/"
    assert client.post(url + "add", json={"language": "eng"}).status_code == 409  # nothing searched yet
    assert client.post(url + "search", json={"language": "klingon"}).status_code == 400
    site.movie(3, "Late Subs")
    site.sub(1, _zip(a__srt=texts["wrong"]), release=["Wrong"], downloads=50)
    site.sub(2, _zip(a__srt=texts["late"]), release=["Right"])
    r = client.post(url + "search", json={"language": "en"}).json()
    assert [c["release"] for c in r["candidates"]] == ["Wrong", "Right"]
    assert r["candidates"][0]["source_name"] == "SubSource"
    assert client.post(url + "add", json={"language": "eng", "number": 5}).status_code == 409
    seen, real = [], subsync.extract

    def watched(*a, progress, **k):  # what the page is told while the video is read
        def ask(position):
            progress(position)
            seen.append(next(x["progress"] for x in client.get(f"/api/media/{m['id']}/subtitles").json()
                             if x["status"] == "syncing"))
        ask(m["duration_s"] / 2)
        real(*a, progress=ask, **k)
    monkeypatch.setattr(subsync, "extract", watched)
    s = _get(app, client, m, number=0)
    assert seen[0] == {"part": 0.45, "eta_s": None, "step": "reading"}
    assert seen[-1]["part"] == pytest.approx(0.9, abs=0.1)
    assert s["progress"] is None
    target = folder / "Late Subs (2024).en.srt"
    assert s["status"] == "synced" and s["path"] == str(target), s["message"]
    assert s["message"] == ("Saved as Late Subs (2024).en.srt, from SubSource: Right. "
                            "It matches the speech after moving it 2.5 s earlier.")
    assert [e.start / 1000 for e in load_subs(target)] == pytest.approx(_expected(library), abs=0.3)
    # A second one never overwrites the first, and both survive a rescan.
    s2 = _get(app, client, m, number=1)
    assert Path(s2["path"]).name == "Late Subs (2024).added.en.srt"
    app.state.scanner.scan(m["library_id"])
    rows = client.get(f"/api/media/{m['id']}/subtitles").json()
    assert {(x["status"], x["language"]) for x in rows} == {("synced", "eng")} and len(rows) == 2
    after = _hashes(folder)
    assert {k: after[k] for k in before} == before


@needs_engines
def test_nothing_fits_and_test_runs(app_env, library, sub):
    app, client, m, texts = _films(app_env, library, protection_mode="dry_run")
    site, _ = sub
    site.movie(3, "Late Subs")
    site.sub(1, _zip(a__srt=texts["wrong"]), release=["Wrong"])
    url = f"/api/media/{m['id']}/subtitles/search"
    client.post(url, json={"language": "eng"})
    s = _get(app, client, m)
    assert s["status"] == "needs_review"
    assert s["message"].startswith("No matching subtitle found on SubSource. Tried 1: Wrong")
    site.sub(2, _zip(a__srt=texts["late"]), release=["Right"])
    client.post(url, json={"language": "eng"})
    s = _get(app, client, m, number=1)
    assert s["status"] == "reported" and "nothing was saved" in s["message"]
    assert not list(Path(m["path"]).parent.glob("*.srt"))


@needs_engines
def test_forced_and_sdh_names(app_env, library, sub):
    app, client, m, texts = _films(app_env, library)
    site, _ = sub
    site.movie(3, "Late Subs")
    site.sub(1, _zip(a__srt=texts["late"]), release=["SDH"], hearingImpaired=True)
    few = "\n\n".join(texts["late"].replace("\r", "").split("\n\n")[:3])
    site.sub(2, _zip(a__srt=few), release=["Forced"], foreignParts=True)
    r = client.post(f"/api/media/{m['id']}/subtitles/search", json={"language": "eng"}).json()["candidates"]
    assert [(c["hearing_impaired"], c["forced"]) for c in r] == [(True, False), (False, True)]
    assert Path(_get(app, client, m, number=0)["path"]).name == "Late Subs (2024).en.sdh.srt"
    s = _get(app, client, m, number=1)
    assert Path(s["path"]).name == "Late Subs (2024).en.forced.srt" and s["forced"]
    assert "check it yourself" in s["message"]


@needs_engines
def test_one_site_down_does_not_hide_the_other(app_env, library, sub, tmp_path):
    app, client, m, texts = _films(app_env, library)
    osite = Site()
    app.state.pool.provider = _provider(osite, app.state.db, tmp_path / "cache")
    osite.add(osite.by_query, 2, texts["late"], release="Right")
    sub[0].fail = [httpx.Response(500), httpx.Response(500)]
    r = client.post(f"/api/media/{m['id']}/subtitles/search", json={"language": "eng"}).json()
    assert [c["source"] for c in r["candidates"]] == ["opensubtitles"]
    assert r["problems"] == [{"source": "SubSource", "message": "SubSource answered HTTP 500"}]


# ---- Plex -------------------------------------------------------------------------
def _plex(app_env, library):
    app, client, m, texts = _films(app_env, library)
    server = PlexServer(m["path"], texts["late"])
    app.state.integrations.transport = httpx.MockTransport(server)
    app.state.pool.plex_subtitles._sleep = lambda s: None
    client.put("/api/integrations/plex", json={"url": "http://plex.test", "key": "P"})
    r = client.post(f"/api/media/{m['id']}/subtitles/search", json={"language": "eng", "source": "plex"}).json()
    assert [c["release"] for c in r["candidates"]] == ["Movie.BluRay"] and r["problems"] == []  # no picture formats
    assert all(method == "GET" for method, _, _ in server.calls)  # searching changes nothing in Plex
    return app, client, m, server


@needs_engines
def test_plex_gives_the_file_and_is_put_back(app_env, library):
    app, client, m, server = _plex(app_env, library)
    s = _get(app, client, m, number=0)
    assert s["status"] == "synced" and s["origin"] == "plex" and "from Plex" in s["message"], s["message"]
    assert Path(s["path"]).name == "Late Subs (2024).en.srt"
    assert [x["id"] for x in server.streams] == [7] and server.selected() == [7]
    assert ("plex", str(Path(m["path"]).parent)) in app.state.integrations._todo  # Plex is asked to look again


@needs_engines
def test_what_was_added_is_shown(app_env, library, monkeypatch):
    """The page says what was chosen, opens its folder, refreshes Plex, and can also put the file into the movie."""
    app, client, m, server = _plex(app_env, library)
    server.gone = True  # Plex did the step, but answers 404
    s = _get(app, client, m, number=0)
    assert s["release"] == "Movie.BluRay" and s["status"] == "synced" and "\n" not in s["message"]
    assert server.selected() == [7] and len(server.streams) == 1
    ran, url = [], f"/api/subtitles/{s['id']}/"
    monkeypatch.setattr(opener.subprocess, "Popen", ran.append)
    monkeypatch.setattr(opener, "available", lambda x: False)
    assert client.post(url + "open").status_code == 409
    monkeypatch.setattr(opener, "available", lambda x: True)
    explorer = os.path.join(os.environ.get("SystemRoot", "C:/Windows"), "explorer.exe")
    assert client.post(url + "open").status_code == 200 and ran == [f'"{explorer}" /select,"{s["path"]}"']
    assert client.post(url + "refresh").json() == {"asked": ["Plex"]}
    assert server.calls[-1][1] == "/library/sections/1/refresh"
    assert client.put(url + "embed", json={"embed": True}).status_code == 200
    assert client.get(f"/api/media/{m['id']}/subtitles").json()[0]["embed"] == 1
    assert client.put("/api/subtitles/999/embed", json={"embed": True}).status_code == 409
    assert client.post("/api/subtitles/999/open").status_code == 404
    items = client.get("/api/subtitles/overview?group=synced").json()["items"]
    assert next(x for x in items if x["id"] == m["id"])["results"] == ["English synced: shifted -2.5 s, from Plex"]
    Path(s["path"]).unlink()
    assert client.post(url + "open").status_code == 404


@needs_engines
def test_plex_changes_that_stay_are_reported(app_env, library):
    app, client, m, server = _plex(app_env, library)
    server.stuck = True
    s = _get(app, client, m, number=0)
    assert s["status"] == "synced" and "subtitle choice for this movie in Plex was not put back" in s["message"]
    assert len(server.streams) == 1  # its copy was still taken out


@needs_engines
def test_plex_does_not_deliver(app_env, library):
    app, client, m, server = _plex(app_env, library)
    server.lost = True
    s = _get(app, client, m, number=0)
    assert s["status"] == "needs_review" and "did not deliver" in s["message"] and "Check the subtitle" in s["message"]
    assert server.selected() == [7]


def test_plex_is_not_used_without_being_asked(app_env):
    app, client = app_env
    client.put("/api/integrations/plex", json={"url": "http://plex.test", "key": "P"})
    assert [s.id for s in app.state.pool.subtitle_sources()] == ["plex"]
    assert app.state.pool.subtitle_sources(automatic=True) == []


# ---- which tracks stay --------------------------------------------------------------
PGS, SRT = "hdmv_pgs_subtitle", "subrip"


@pytest.mark.parametrize("choice,added,kept,rescued", [
    ({"mode": "keep"}, [], [0, 1, 2, 3, 4], []),
    ({"mode": "text"}, [], [1, 2, 3, 4], [4]),  # French has nothing else; forced pictures stay
    ({"mode": "text"}, ["fra"], [1, 2, 3], []),
    ({"mode": "choose", "keep": [1]}, [], [1, 4], [4]),
    ({"mode": "choose", "keep": [1], "confirmed": True}, [], [1], []),
    ({"mode": "choose", "keep": []}, ["eng"], [4], [4])])
def test_track_decision(choice, added, kept, rescued):
    subs = [SubtitleTrack(PGS, "eng", False, True), SubtitleTrack(SRT, "eng", False, False),
            SubtitleTrack(PGS, "eng", True, False), SubtitleTrack(PGS, "eng", False, False, "Forced"),
            SubtitleTrack(PGS, "fre", False, False)]
    assert tracks.decide_subtitles({}, subs, choice, added) == (kept, rescued)


def _convert(app, client, m, **body):
    r = client.post("/api/queue", json={"media_ids": [m["id"]], "convert_again": True, **body})
    assert r.status_code == 200, r.text
    job = _run_next(app)
    assert job["status"] == "review_required", job["message"] + job["log"][-3000:]
    return job, probe(job["output_path"])[0].subtitles


@needs_engines
def test_chosen_subtitle_goes_into_the_film_and_tracks_are_chosen(app_env, library, sub):
    app, client, _, texts = _films(app_env, library, add_synced_subtitles=False)
    m = _media(client, "Embedded Subs")
    original = hashlib.sha256(Path(m["path"]).read_bytes()).hexdigest()
    site, _ = sub
    site.movie(3, "Embedded Subs")
    site.sub(2, _zip(a__srt=texts["late"]), release=["Right"])
    for bad in ({"keep_tracks": [9]}, {}):
        body = {"media_ids": [m["id"]], "subtitle_tracks": "choose", **bad}
        assert client.post("/api/queue", json=body).status_code == 400
    # Without a replacement the last English track stays, unless the user agreed.
    job, subs = _convert(app, client, m, subtitle_tracks="choose", keep_tracks=[])
    assert len(subs) == 1
    assert "Subtitle tracks: Kept 1 text track (English), because nothing replaces it." in job["message"]
    client.post(f"/api/jobs/{job['id']}/reject")
    client.post(f"/api/media/{m['id']}/subtitles/search", json={"language": "eng"})
    assert _get(app, client, m, embed=True)["embed"] == 1
    job, subs = _convert(app, client, m, subtitle_tracks="choose", keep_tracks=[])
    assert [(s.language, s.title, s.default, s.forced) for s in subs] == [("eng", "English (synced)", False, False)]
    assert "Subtitle tracks: Removed 1 text track, added English (synced)." in job["message"]
    assert hashlib.sha256(Path(m["path"]).read_bytes()).hexdigest() == original
    assert json.loads(job["subtitle_tracks"])["keep"] == []


@needs_engines
def test_nothing_is_lost_when_the_new_track_cannot_be_added(app_env, library, sub, monkeypatch):
    app, client, _, texts = _films(app_env, library)
    m = _media(client, "Embedded Subs")
    from mediaopt import subtracks
    real = subtracks.add_to_video

    def broken(ffmpeg, ffprobe, out, added, *a):
        if added:
            raise RuntimeError("disk error")
        return real(ffmpeg, ffprobe, out, added, *a)
    monkeypatch.setattr(subtracks, "add_to_video", broken)
    client.post("/api/queue", json={"media_ids": [m["id"]], "subtitle_tracks": "choose", "keep_tracks": []})
    with pytest.raises(RuntimeError, match="new subtitles could not be added"):  # fails the job
        _run_next(app)


def test_library_default_for_tracks(app_env, tmp_path):
    _, client = app_env
    (tmp_path / "m").mkdir()
    lib = client.post("/api/libraries", json={"name": "a", "kind": "movies", "root_path": str(tmp_path / "m")}).json()
    assert lib["subtitle_tracks"] == "keep"
    url = f"/api/libraries/{lib['id']}"
    assert client.patch(url, json={"subtitle_tracks": "choose"}).status_code == 422
    assert client.patch(url, json={"subtitle_tracks": "text"}).json()["subtitle_tracks"] == "text"


def _file(client, m, text, name="C:\\Somewhere\\My subs.srt", **body):
    data = base64.b64encode(text if isinstance(text, bytes) else text.encode()).decode()
    return client.post(f"/api/media/{m['id']}/subtitles/file",
                       json={"name": name, "data": data, "language": "eng", **body})


@needs_engines
def test_own_file(app_env, library):
    app, client, m, texts = _films(app_env, library)
    folder, work = Path(m["path"]).parent, app.state.subs.work_dir
    for text, name, why in ((b"PG" * 50, "a.sup", "text subtitle"), (b"\x00\x01" * 50, "a.srt", "not a text subtitle"),
                            ("", "a.srt", "not a text subtitle")):
        r = _file(client, m, text, name)
        assert r.status_code == 400 and why in r.text, r.text
    assert client.post(f"/api/media/{m['id']}/subtitles/file", json={
        "name": "a.srt", "data": "%%", "language": "eng"}).status_code == 400

    def rows():
        return {s["id"]: s for s in client.get(f"/api/media/{m['id']}/subtitles").json()}
    # It fits after a correction.
    one = _file(client, m, texts["late"], embed=True).json()["id"]
    assert rows()[one]["status"] == "queued"
    assert _file(client, m, texts["late"]).status_code == 409  # one at a time
    assert app.state.subs.run_next()
    s = rows()[one]
    target = folder / "Late Subs (2024).en.srt"
    assert s["status"] == "synced" and s["path"] == str(target) and s["embed"] and s["release"] == "My subs.srt"
    assert s["message"] == ("Saved as Late Subs (2024).en.srt, from your own file: My subs.srt. "
                            "It matches the speech after moving it 2.5 s earlier.")
    assert [e.start / 1000 for e in load_subs(target)] == pytest.approx(_expected(library), abs=0.3)
    # It belongs to another film: refused, unless the user does not want the check.
    before = _hashes(folder)
    two = _file(client, m, texts["wrong"]).json()["id"]
    assert app.state.subs.run_next()
    s = rows()[two]
    assert s["status"] == "needs_review" and s["message"].startswith("Your file was not added: My subs.srt (score")
    assert _hashes(folder) == before
    three = _file(client, m, texts["wrong"], check=False).json()["id"]
    s = rows()[three]
    assert len(rows()) == 2 and s["status"] == "synced" and "without comparing" in s["message"]
    assert load_subs(s["path"])[0].text and Path(s["path"]).name == "Late Subs (2024).added.en.srt"
    assert not app.state.subs.run_next() and not list(work.glob("own-*"))
