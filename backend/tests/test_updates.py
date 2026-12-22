"""Daily and manual GitHub checks use the same local result. No external requests."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from mediaopt import updates
from mediaopt.db import Database

NEXT = {"tag_name": "v0.1.7.10", "assets": [
    {"name": "MediaOptimizer-0.1.7.10-setup.exe", "size": 100, "state": "uploaded",
     "browser_download_url": "https://example.invalid/bad"},
    {"name": "other.exe", "size": 200, "state": "uploaded"}]}


def _stub(monkeypatch, response):
    calls = []

    async def handle(self, request):
        assert str(request.url) == "https://api.github.com/repos/Amazing-Earth/media-optimizer/releases/latest"
        assert request.method == "GET" and not request.content
        assert not {"authorization", "cookie", "referer"} & set(request.headers)
        calls.append(request)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    return calls


def test_daily_persists_restarts_sleep_and_manual(tmp_path, monkeypatch):
    now = 2_000_000_000
    monkeypatch.setattr(updates, "time", SimpleNamespace(time=lambda: now))
    calls = _stub(monkeypatch, httpx.Response(200, json=NEXT))
    path = tmp_path / "checks.db"
    db = Database(path)
    first = asyncio.run(updates.ReleaseChecks(db).check())
    assert first["checked_at"] == now and first["daily"] and len(calls) == 1
    assert first["release"]["tag_name"] == NEXT["tag_name"]
    assert "example.invalid" not in json.dumps(first) and len(first["release"]["assets"]) == 1
    db.close()
    db = Database(path)
    checks = updates.ReleaseChecks(db)
    now += 86399
    assert asyncio.run(checks.check()) == first and len(calls) == 1
    now += 1
    assert asyncio.run(checks.check())["checked_at"] == now and len(calls) == 2
    now += 3 * 86400
    asyncio.run(checks.check())
    asyncio.run(checks.check())
    assert len(calls) == 3
    now += 10
    asyncio.run(checks.check(manual=True))
    now += 86399
    asyncio.run(checks.check())
    assert len(calls) == 4
    db.close()


def test_manual_check_and_opt_out(app_env, monkeypatch):
    app, client = app_env
    calls = _stub(monkeypatch, httpx.Response(404))
    setting = "/api/settings/daily_update_checks"
    assert client.put(setting, json={"value": 1}).status_code == 400
    assert client.put(setting, json={"value": False}).is_success
    checks = updates.ReleaseChecks(app.state.db)
    assert asyncio.run(checks.check()) == {"daily": False}
    assert not calls
    result = client.post("/api/system/check-updates").json()
    assert result["release"] is None and result["checked_at"] and not result["daily"]
    assert client.get("/api/system/status").json()["updates"] == result
    assert client.put(setting, json={"value": True}).is_success
    assert asyncio.run(checks.check())["daily"]
    assert len(calls) == 1


@pytest.mark.parametrize("response,error", [
    (httpx.ConnectError("offline"), "offline"), (httpx.ReadTimeout("slow"), "timeout"),
    (httpx.Response(429), "limited"), (httpx.Response(503), "unavailable"),
    (httpx.Response(302, headers={"Location": "https://example.invalid"}), "unavailable"),
    (httpx.Response(200, json={"bad": True}), "invalid"),
    (httpx.Response(200, json={**NEXT, "prerelease": True}), "invalid"),
    (httpx.Response(200, json={**NEXT, "draft": True}), "invalid"),
])
def test_failed_check_waits_until_due(response, error, monkeypatch):
    db = Database(":memory:")
    checks = updates.ReleaseChecks(db)
    calls = _stub(monkeypatch, response)
    assert asyncio.run(checks.check())["error"] == error
    assert asyncio.run(checks.check())["error"] == error
    assert len(calls) == 1
    _stub(monkeypatch, httpx.Response(404))
    assert "error" not in asyncio.run(checks.check(manual=True))
    db.close()


def test_overlap_and_background_loop(monkeypatch):
    async def run():
        db = Database(":memory:")
        checks = updates.ReleaseChecks(db)
        started, finish = asyncio.Event(), asyncio.Event()
        calls = []

        async def fetch():
            calls.append(1)
            started.set()
            await finish.wait()
            return NEXT

        monkeypatch.setattr(updates, "_fetch", fetch)
        task = asyncio.create_task(checks.run())
        await asyncio.wait_for(started.wait(), 2)
        other = asyncio.create_task(checks.check(manual=True))
        await asyncio.sleep(0)
        finish.set()
        assert (await other)["release"] == NEXT
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(calls) == 1
        db.close()

    asyncio.run(run())
