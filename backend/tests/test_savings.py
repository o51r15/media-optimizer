"""Savings are a search filter. Only integrity checks can fail a completed encode."""
from pathlib import Path

import pytest
from conftest import HAVE_ENGINES
from test_e2e import _media, _run_next, _setup
from test_movein import _job, _library, _video

from mediaopt import jobs, subtracks
from mediaopt.engines import verify
from mediaopt.engines.ffprobe import probe
from mediaopt.replace import sha256_file


def test_savings_filter_before_counts_and_paging(app_env, tmp_path):
    app, client = app_env
    db = app.state.db
    lib = _library(db, str(tmp_path))
    for title, size, estimate in [("Exact", 10000, 8000), ("Below", 10000, 8001), ("Unknown", 100, None),
                                  ("Best", 100, 40), ("Empty", 0, 0), ("Gain", 100, 99), ("Larger", 100, 110)]:
        _video(db, lib, title, title=title, status="eligible", size_bytes=size, est_size_bytes=estimate)

    def page(**params):
        r = client.get("/api/media", params={"kind": "movies", "sort": "savings_pct", **params})
        assert r.status_code == 200, r.text
        return r.json()

    top = page(min_savings_pct=20, limit=1)
    assert top["total"] == top["counts"]["all"] == top["counts"]["eligible"] == 2
    assert top["items"][0]["title"] == "Best"
    assert page(min_savings_pct=20, offset=1)["items"][0]["title"] == "Exact"
    assert page(min_savings_pct=20, order="asc")["items"][0]["title"] == "Exact"
    assert page(min_savings_pct=20, sort="savings")["items"][0]["title"] == "Exact"
    assert page(min_savings_pct=20, status="failed")["counts"]["eligible"] == 2
    assert page(min_savings_pct=20, q="Below")["total"] == 0
    assert page(min_savings_pct=19.99)["total"] == 3
    assert page(min_savings_pct=1)["total"] == 4
    assert page(sort="status")["total"] == 7
    for bad in (-1, 101, "nan"):
        assert client.get("/api/media", params={"min_savings_pct": bad}).status_code == 422


def test_previous_result_for_same_source_and_profile(app_env, tmp_path):
    app, client = app_env
    db = app.state.db
    lib = _library(db, str(tmp_path))
    mid = _video(db, lib, "movie", size_bytes=1000, est_size_bytes=400, status="eligible")
    legacy = "rejected: savings above threshold (16.2% (min 20%))"
    for size, fields in [(650, {}), (838, {}), (600, {"source_mtime_ns": 2}), (350, {"profile": "maximum_quality"}),
                         (510, {"source_size": 990}), (500, {"message": "rejected by user"})]:
        args = {"source_size": 1000, "source_mtime_ns": 1, "message": legacy, **fields}
        _job(db, mid, "rejected", "2026-12-19", output_size=size, **args)
    _job(db, mid, "failed", "2026-12-19", source_size=1000, source_mtime_ns=1, output_size=50)
    url = "/api/media?kind=movies"
    assert client.get(url + "&min_savings_pct=20").json()["total"] == 0
    res = client.get(url + "&min_savings_pct=16.2").json()
    assert res["total"] == 1 and res["items"][0]["last_output_size"] == 838
    db.execute("UPDATE media_files SET mtime_ns=3")
    assert client.get(url).json()["items"][0]["est_size_bytes"] == 400


@pytest.mark.skipif(not HAVE_ENGINES, reason="engines not installed")
@pytest.mark.parametrize("percent,decodes", [(99, True), (100, True), (105, True), (99, False)])
def test_size_does_not_discard_a_verified_file(app_env, library, monkeypatch, percent, decodes):
    # Isolate size and decode outcomes while keeping the worker, verification rules, hashing and staging real.
    app, client, _ = _setup(app_env, library, min_savings_pct=20, add_synced_subtitles=False)
    media = _media(client, "Big Buck Test")
    src = Path(media["path"])
    before = src.read_bytes()
    info = probe(str(src))[0]
    size = len(before) * percent // 100

    def encode(jid, cmd, log):
        Path(cmd[cmd.index("-o") + 1]).write_bytes(b"x" * size)

    monkeypatch.setattr(app.state.pool, "_encode", encode)
    monkeypatch.setattr(subtracks, "add_to_video", lambda *a: None)
    monkeypatch.setattr(verify, "probe", lambda *a: (info, {}))
    monkeypatch.setattr(verify, "decode_check", lambda *a, **kw: (decodes, "fixture"))
    jobs.enqueue(app.state.db, [media["id"]])
    job = _run_next(app)
    assert src.read_bytes() == before
    out = Path(job["output_path"])
    if not decodes:
        assert job["status"] == "failed" and "decodes without errors" in job["message"]
        assert not out.exists()
        return
    assert job["status"] == "review_required", job["message"]
    assert job["verified_sha256"] == sha256_file(out) and out.stat().st_size == size
    assert ("No space saved" in job["message"]) == (percent >= 100)
    assert client.post(f"/api/jobs/{job['id']}/reject").status_code == 200
    assert src.read_bytes() == before and not out.exists()
