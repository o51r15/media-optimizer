"""OpenSubtitles search, download limits and picking, against a fake site. No real requests are made."""
import hashlib
import json
import random
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from conftest import HAVE_ENGINES
from test_e2e import _media, _run_next, _setup
from test_synced_tracks import _expected, _starts

from mediaopt.db import Database
from mediaopt.engines.ffprobe import probe
from mediaopt.engines.subsync import load_subs
from mediaopt.providers import opensubtitles as osub
from mediaopt.providers.opensubtitles import OpenSubtitles, Query

needs_engines = pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC).timestamp()
MIDNIGHT = datetime(2026, 12, 16, tzinfo=UTC).timestamp()


class Site:
    """Behaves as the official documentation describes."""

    def __init__(self):
        self.by_hash, self.by_query, self.texts = [], [], {}
        self.remaining, self.password, self.valid_tokens = 20, "right", set()
        self.base_url, self.fail, self.calls = "api.opensubtitles.com", {}, []

    def add(self, where, file_id, text="", **attrs):
        a = {"language": "en", "release": f"rel-{file_id}", "download_count": 10, "ratings": 0,
             "moviehash_match": where is self.by_hash, "files": [{"file_id": file_id}], **attrs}
        where.append({"attributes": a})
        self.texts[file_id] = text

    def count(self, path):
        return sum(1 for _, p, _ in self.calls if p == path)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path.removeprefix("/api/v1")
        params = dict(request.url.params)
        if host == "www.opensubtitles.com":
            assert "api-key" not in request.headers and "authorization" not in request.headers
            self.calls.append(("GET", "file", params))
            return httpx.Response(200, text=self.texts[int(path.rsplit("/", 1)[1])])
        assert host in osub.API_HOSTS
        assert request.headers["api-key"] == "app-key" and request.headers["accept"] == "*/*"
        assert request.headers["user-agent"].startswith("MediaOptimizer v")
        self.calls.append((request.method, path, params))
        if self.fail.get(path):
            return self.fail[path].pop(0)
        auth = request.headers.get("authorization", "").removeprefix("Bearer ")
        if path == "/login":
            if json.loads(request.content) != {"username": "sam", "password": self.password}:
                return httpx.Response(401, json={"message": "Error, invalid username/password", "status": 401})
            token = f"t{len(self.calls)}"
            self.valid_tokens = {token}
            return httpx.Response(200, json={"token": token, "base_url": self.base_url, "status": 200,
                                             "user": {"allowed_downloads": 20}})
        if path == "/subtitles":
            query = request.url.query.decode()
            assert query == query.lower() and list(params) == sorted(params)
            return httpx.Response(200, json={"data": self.by_hash if "moviehash" in params else self.by_query})
        if auth not in self.valid_tokens:
            return httpx.Response(500 if path == "/infos/user" else 406, json={"message": "invalid token"})
        if path == "/infos/user":
            return httpx.Response(200, json={"data": {"allowed_downloads": 20,
                                                      "remaining_downloads": max(self.remaining, 0)}})
        if path == "/download":
            fid = json.loads(request.content)["file_id"]
            self.remaining -= 1
            info = {"remaining": self.remaining, "reset_time_utc": "2026-12-16T00:00:00.000Z"}
            if self.remaining < 0:
                return httpx.Response(406, json={**info, "message": "You have downloaded your allowed 20 subtitles"})
            return httpx.Response(200, json={**info, "link": f"https://www.opensubtitles.com/download/{fid}"})
        return httpx.Response(200, json={})


@pytest.fixture
def site():
    return Site()


def _provider(site, db, cache, clock=lambda: NOW, account=True):
    p = OpenSubtitles(db, cache, transport=httpx.MockTransport(site), sleep=lambda s: None, clock=clock)
    if account:
        osub.secrets.set_secret(osub.SERVICE, "api-key", "app-key")
        p.set_account("sam", "right")
    return p


@pytest.fixture
def provider(site, tmp_path):
    return _provider(site, Database(tmp_path / "p.db"), tmp_path / "cache")


@pytest.fixture
def video(tmp_path):
    f = tmp_path / "Moth-Man (2015).mkv"
    f.write_bytes(random.Random(1).randbytes(200_000))
    return f


def _query(video, **kw):
    return Query(**{"path": str(video), "language": "eng", "title": "Moth-Man", "year": 2015, **kw})


# ---- client -----------------------------------------------------------------
def test_movie_hash(tmp_path):
    f = tmp_path / "v"
    f.write_bytes(b"\0" * 200_000)
    assert osub.movie_hash(str(f)) == f"{200_000:016x}"  # padded; the sums are zero
    f.write_bytes(b"\1" + b"\0" * 199_990 + b"\xff" * 9)
    assert osub.movie_hash(str(f)) == f"{(200_000 + 1 + 0xFFFFFFFFFFFFFFFF + (0xFF << 56)) % 2**64:016x}"
    f.write_bytes(b"x" * 1000)
    assert osub.movie_hash(str(f)) is None


def test_movies_over_the_sites_size_limit_have_no_hash(monkeypatch):
    monkeypatch.setattr(osub.os.path, "getsize", lambda p: 55_000_000_000)
    assert osub.movie_hash("no such file is opened") is None


def test_external_ids():
    assert osub.external_ids(r"M:\x\Moth-Man (2015) {imdb-tt0123456}\a.mkv") == {"imdb_id": 123456}
    assert osub.external_ids("/m/Show [tmdbid-693]/a.mkv") == {"tmdb_id": 693}
    assert osub.external_ids("/m/Attack 1234567/a.mkv") == {}


def test_exact_file_first_then_title_search_only_if_needed(site, provider, video):
    site.add(site.by_hash, 1, download_count=5)
    site.add(site.by_query, 1, moviehash_match=True)  # the same subtitle again
    site.add(site.by_query, 2, download_count=100, feature_details={"title": "Moth-Man and the Wasp", "year": 2015})
    site.add(site.by_query, 3, download_count=50, feature_details={"title": "Moth Man", "year": 2015})
    found = provider.search(_query(video))
    assert next(found).file_id == 1
    assert site.count("/subtitles") == 1
    assert [c.file_id for c in found] == [3, 2]
    _, _, params = site.calls[-1]
    assert params == {"ai_translated": "exclude", "foreign_parts_only": "exclude", "hearing_impaired": "exclude",
                      "languages": "en", "query": "moth man", "type": "movie", "year": "2015"}


def test_unsuitable_results_dropped(site, provider, video):
    for i, bad in enumerate([{"hearing_impaired": True}, {"ai_translated": True}, {"machine_translated": True},
                             {"foreign_parts_only": True}, {"language": "fr"}, {"files": [{"file_id": 1}] * 2},
                             {"feature_details": {"title": "Moth-Man", "year": 1990}}]):
        site.add(site.by_query, 10 + i, **bad)
    assert list(provider.search(_query(video))) == []
    assert [c.file_id for c in provider.search(_query(video, hearing_impaired=True))] == [10]


def test_episode_search_uses_numbers_and_show_id(site, provider, tmp_path):
    f = tmp_path / "Show {tvdb-1} tt0410975 - S01E05.mkv"
    f.write_bytes(b"x")  # too small for a hash
    site.add(site.by_query, 1, feature_details={"parent_title": "Show", "season_number": 1, "episode_number": 5})
    site.add(site.by_query, 2, feature_details={"parent_title": "Show", "season_number": 1, "episode_number": 6})
    q = _query(f, kind="tv", series="Show", season=1, episode=5)
    assert [c.file_id for c in provider.search(q)] == [1]
    assert site.calls[0][2]["parent_imdb_id"] == "410975" and site.calls[0][2]["episode_number"] == "5"
    site.calls.clear()
    assert list(provider.search(_query(f, kind="tv", series="Show", season=1))) == [] and not site.calls


def test_download_is_cached_and_quota_recorded(site, provider, video):
    site.add(site.by_hash, 1, _srt("hello"))
    c = next(provider.search(_query(video)))
    assert provider.download(c).read_text() == _srt("hello")
    assert provider.download(c).read_text() == _srt("hello")
    assert site.count("/download") == 1 and site.count("/login") == 1
    assert provider.status()["quota"] == {"remaining": 19, "allowed": 20, "reset_at": MIDNIGHT}


def _srt(line):
    return f"1\n00:00:01,000 --> 00:00:02,000\n{line}\n\n"


def _candidate(n=1):
    return osub.Candidate(n, "r", False, False, 0, 0)


def test_quota_is_never_exceeded_and_resets(site, tmp_path):
    now = [NOW]
    p = _provider(site, Database(tmp_path / "p.db"), tmp_path / "c", clock=lambda: now[0])
    site.texts = {1: _srt("a"), 2: _srt("b")}
    site.remaining = 1
    p.download(_candidate(1))
    with pytest.raises(osub.QuotaExhausted, match="2026-12-16 00:00 UTC"):
        p.download(_candidate(2))
    assert site.count("/download") == 1  # refused here, without asking the site
    now[0] = MIDNIGHT + 1
    site.remaining = 20
    assert p.status()["quota"]["remaining"] is None
    assert p.download(_candidate(2)).read_text() == _srt("b")


def test_quota_used_up_elsewhere(site, provider):
    provider.check_account()
    site.remaining = 0  # another app used the rest after our check
    with pytest.raises(osub.QuotaExhausted):
        provider.download(_candidate())
    with pytest.raises(osub.QuotaExhausted):
        provider.download(_candidate())
    assert site.count("/download") == 1


def test_refused_login_is_not_repeated(site, provider, tmp_path):
    site.password = "changed"
    for _ in range(3):
        with pytest.raises(osub.LoginFailed):
            provider.download(_candidate())
    assert site.count("/login") == 1 and not provider.ready
    again = _provider(site, provider.db, tmp_path / "c", account=False)  # after a restart
    with pytest.raises(osub.LoginFailed):
        again.check_account()
    assert site.count("/login") == 1
    provider.set_account("sam", "changed")
    assert provider.check_account()["quota"]["remaining"] == 20


def test_expired_token_during_search(site, provider, video):
    provider.check_account()
    provider._token_until = NOW - 1
    site.add(site.by_hash, 2)
    assert next(provider.search(_query(video))).file_id == 2
    assert site.count("/login") == 2


def test_expired_token_signs_in_again(site, provider):
    provider.check_account()
    site.valid_tokens.clear()
    site.texts[1] = _srt("a")
    provider.download(_candidate())
    assert site.count("/login") == 2 and site.remaining == 19


def test_busy_site_retried_for_searches_but_never_for_downloads(site, provider, video):
    busy = httpx.Response(429, json={"message": "Throttle limit reached."}, headers={"ratelimit-reset": "1"})
    site.fail["/subtitles"] = [busy]
    site.add(site.by_hash, 1, "x")
    assert next(provider.search(_query(video))).file_id == 1
    site.fail["/download"] = [httpx.Response(503)]
    with pytest.raises(osub.ProviderError, match="503"):
        provider.download(_candidate())
    assert site.count("/download") == 1


def test_key_is_not_sent_to_other_hosts(site, provider, video):
    site.fail["/subtitles"] = [httpx.Response(301, headers={"location": "https://evil.example/api/v1/subtitles"})]
    with pytest.raises(osub.ProviderError, match="unexpected address"):
        next(provider.search(_query(video)))
    site.fail["/subtitles"] = [httpx.Response(301, headers={"location": "/api/v1/subtitles?languages=en"})]
    site.add(site.by_query, 4)
    assert next(provider.search(_query(video))).file_id == 4
    provider.check_account()
    site.fail["/download"] = [httpx.Response(200, json={"link": "http://127.0.0.1/x", "remaining": 5})]
    with pytest.raises(osub.ProviderError, match="unexpected download address"):
        provider.download(_candidate(9))


def test_unknown_server_name_ignored(site, provider):
    site.base_url = "evil.example"
    provider.check_account()
    site.base_url = "vip-api.opensubtitles.com"
    provider.check_account()
    assert provider._host == "vip-api.opensubtitles.com"


def test_nothing_is_sent_before_setup(site, tmp_path):
    p = _provider(site, Database(tmp_path / "p.db"), tmp_path / "c", account=False)
    assert not p.ready
    with pytest.raises(osub.NotConfigured):
        p.check_account()
    assert site.calls == []


# ---- account settings -------------------------------------------------------
def test_account_api_never_shows_or_stores_the_password(app_env, site, safe_credentials):
    app, client = app_env
    url = "/api/integrations/opensubtitles"
    assert client.get(url).json()["ready"] is False
    assert client.post(url + "/check").status_code == 400
    osub.secrets.set_secret(osub.SERVICE, "api-key", "app-key")
    app.state.pool.provider._http = httpx.Client(transport=httpx.MockTransport(site))
    site.password = "s3cret-pass"
    r = client.put(url, json={"username": "sam", "password": "s3cret-pass"})
    assert r.json()["ready"] and site.calls == []  # saving does not contact the site
    checked = client.post(url + "/check")
    assert checked.json()["quota"]["remaining"] == 20
    assert ("MediaOptimizer/OpenSubtitles", "password") in safe_credentials.data
    everything = r.text + checked.text + client.get("/api/settings").text + client.get("/api/events").text
    everything += "\n".join(app.state.db._conn.iterdump())
    assert "s3cret-pass" not in everything and "app-key" not in everything
    assert client.delete(url).json()["username"] is None
    assert list(safe_credentials.data) == [("MediaOptimizer/OpenSubtitles", "api-key")]


def test_library_download_settings(app_env, tmp_path):
    _, client = app_env
    (tmp_path / "m").mkdir()
    body = {"name": "a", "kind": "movies", "root_path": str(tmp_path / "m")}
    assert client.post("/api/libraries", json={**body, "subtitle_languages": ["klingon"]}).status_code == 400
    lib = client.post("/api/libraries", json=body).json()
    assert lib["download_subtitles"] == 0
    client.patch(f"/api/libraries/{lib['id']}", json={"download_subtitles": True, "subtitle_languages": ["en", "fre"]})
    got = client.get("/api/libraries").json()[0]
    assert got["download_subtitles"] == 1 and got["subtitle_languages"] == ["eng", "fra"]
    for value, code in ((0, 400), (5, 200), ("x", 400)):
        assert client.put("/api/settings/opensubtitles_max_candidates", json={"value": value}).status_code == code


# ---- picking a subtitle with the real sync check ------------------------------
def _prepare(app_env, library, site, tmp_path, **lib):
    """A movie with no subtitles, and a fake site."""
    folder = library / "Subtitles" / "Late Subs (2024)"
    texts = {"late": (folder / "Late Subs (2024).en.srt").read_text(encoding="utf-8"),
             "wrong": next((library / "Subtitles" / "Wrong Subs (2024)").glob("*.srt")).read_text(encoding="utf-8")}
    (folder / "Late Subs (2024).en.srt").unlink()
    app = app_env[0]
    p = _provider(site, app.state.db, tmp_path / "cache")
    app.state.pool.provider = p
    app, client, _ = _setup(app_env, library, sub="Subtitles", min_savings_pct=0, download_subtitles=True, **lib)
    return app, client, _media(client, "Late Subs"), texts


def _convert(app, client, m):
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in Path(m["path"]).parent.iterdir()}
    client.post("/api/queue", json={"media_ids": [m["id"]]})
    job = _run_next(app)
    assert job["status"] == "review_required", job["message"] + job["log"][-3000:]
    after = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in Path(m["path"]).parent.iterdir()}
    assert after.pop(Path(job["output_path"])) and after == before  # only the converted file was added
    return job, probe(job["output_path"])[0]


@needs_engines
def test_conversion_adds_second_candidate_when_first_does_not_fit(app_env, library, site, tmp_path):
    app, client, m, texts = _prepare(app_env, library, site, tmp_path)
    site.add(site.by_hash, 1, texts["wrong"], release="Wrong")
    site.add(site.by_query, 2, texts["late"], release="Right")
    job, info = _convert(app, client, m)
    assert [(s.language, s.title, s.default, s.forced) for s in info.subtitles] == [
        ("eng", "English (OpenSubtitles, synced)", False, False)]
    assert _starts(job["output_path"], 0, tmp_path) == pytest.approx(_expected(library), abs=0.3)
    assert "English from OpenSubtitles: added Right" in job["message"] and site.remaining == 18


@needs_engines
def test_conversion_reports_when_none_fit_and_respects_the_limit(app_env, library, site, tmp_path):
    app, client, m, texts = _prepare(app_env, library, site, tmp_path)
    for i in range(1, 6):
        site.add(site.by_query, i, texts["wrong"], release=f"W{i}", download_count=100 - i)
    job, info = _convert(app, client, m)
    assert info.subtitles == [] and site.remaining == 17
    assert "no matching subtitle found on OpenSubtitles: download limit per title reached. Tried 3: W1 (score" \
        in job["message"]


@needs_engines
def test_conversion_continues_when_quota_is_used_up(app_env, library, site, tmp_path):
    app, client, m, texts = _prepare(app_env, library, site, tmp_path)
    site.add(site.by_hash, 1, texts["late"])
    site.remaining = 0
    job, info = _convert(app, client, m)
    assert info.subtitles == [] and "downloads are used up" in job["message"] and site.count("/download") == 0


@needs_engines
@pytest.mark.parametrize("title", ["Good Subs", "Embedded Subs"])
def test_no_search_when_the_language_is_there(app_env, library, site, tmp_path, title):
    app, client, _, _ = _prepare(app_env, library, site, tmp_path)
    _convert(app, client, _media(client, title))
    assert site.calls == []


@needs_engines
def test_sync_action_saves_a_new_file_after_approval(app_env, library, site, tmp_path):
    app, client, m, texts = _prepare(app_env, library, site, tmp_path)
    site.add(site.by_hash, 1, texts["late"], release="Right")
    assert client.post("/api/subtitles/sync", json={"media_ids": [m["id"]]}).json()["queued"] == 1
    assert app.state.subs.run_next()
    s = client.get(f"/api/media/{m['id']}/subtitles").json()[0]
    target = Path(m["path"]).with_name("Late Subs (2024).en.srt")
    assert s["status"] == "review_required" and s["origin"] == "opensubtitles" and len(s["preview"]) == 5
    assert not target.exists()
    app.state.scanner.scan(m["library_id"])  # a rescan keeps the waiting result
    assert client.post(f"/api/subtitles/{s['id']}/approve").status_code == 200
    assert [e.start / 1000 for e in load_subs(target)] == pytest.approx(_expected(library), abs=0.3)
    app.state.scanner.scan(m["library_id"])
    rows = client.get(f"/api/media/{m['id']}/subtitles").json()
    assert [(r["status"], r["path"]) for r in rows] == [("synced", str(target))]
    client.post("/api/subtitles/sync", json={"media_ids": [m["id"]]})
    assert not app.state.subs.run_next()  # nothing is missing any more


@needs_engines
def test_sync_action_reports_no_match_and_retry_costs_nothing(app_env, library, site, tmp_path):
    app, client, m, texts = _prepare(app_env, library, site, tmp_path)
    site.add(site.by_hash, 1, texts["wrong"], release="Wrong")
    for _ in range(2):
        assert client.post("/api/subtitles/sync", json={"media_ids": [m["id"]]}).json()["queued"] == 1
        app.state.subs.run_next()
        s = client.get(f"/api/media/{m['id']}/subtitles").json()[0]
        assert s["status"] == "needs_review" and "Tried 1: Wrong (score" in s["message"]
    assert site.remaining == 19 and not list(Path(m["path"]).parent.glob("*.srt"))


@needs_engines
def test_check_on_the_convert_screen_looks_online(app_env, library, site, tmp_path):
    """Chosen for one conversion, in a library where downloading is off."""
    app, client, m, texts = _prepare(app_env, library, site, tmp_path)
    app.state.db.execute("UPDATE libraries SET download_subtitles=0")
    site.add(site.by_query, 2, texts["late"], release="Right")
    assert client.post("/api/queue/preview", json={"media_ids": [m["id"]]}).json()["opensubtitles"] is True
    client.post("/api/queue", json={"media_ids": [m["id"]], "check_subtitles": True})
    job = _run_next(app)
    assert len(probe(job["output_path"])[0].subtitles) == 1
    assert "\nSubtitle check: Added English text subtitles from OpenSubtitles." in job["message"]
