"""Passwords and keys stay in the credential store."""
import httpx
import keyring
import pytest
from conftest import ROOT

from mediaopt import secrets
from mediaopt.providers import opensubtitles

WORD = "s3cret-Word"


def test_nothing_secret_leaves_the_store(app_env, safe_credentials, capfd, caplog, monkeypatch):
    def unreachable(self, request):
        raise httpx.ConnectError(f"no answer to {request.headers}")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", unreachable)
    app, client = app_env
    caplog.set_level("DEBUG")
    sent = {"/api/integrations/opensubtitles": {"username": "me", "password": WORD},
            "/api/integrations/subsource": {"key": WORD},
            **{f"/api/integrations/{a}": {"url": "http://127.0.0.1:1", "key": WORD}
               for a in ("radarr", "sonarr", "plex", "jellyfin")}}
    for url, body in sent.items():
        r = client.put(url, json=body)
        assert r.status_code == 200 and WORD not in r.text, (url, r.text)
    assert sum(v == WORD for v in safe_credentials.data.values()) == len(sent)
    hook = client.post("/api/integrations/radarr/webhook-password").json()["password"]  # shown this once

    # Everything that can be read through the API, including failures.
    client.post("/api/integrations/radarr/test")
    pages = [r.path for r in app.routes if "GET" in getattr(r, "methods", ()) and r.path.startswith("/api/")
             and "{" not in r.path and "events/stream" not in r.path]
    assert len(pages) > 15
    for page in [*pages, *sent]:
        text = client.get(page).text
        assert WORD not in text and hook not in text, page
    # And everything on disk.
    app.state.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    for f in app.state.settings.data_dir.rglob("*"):
        if f.is_file():
            data = f.read_bytes()
            assert WORD.encode() not in data and hook.encode() not in data, f
    out = capfd.readouterr()
    assert WORD not in out.out + out.err + caplog.text


def test_refused_input_is_not_repeated(app_env):
    _, client = app_env
    r = client.put("/api/integrations/opensubtitles", json={"username": "me", "password": WORD * 100})
    assert r.status_code == 422 and WORD not in r.text
    assert r.json()["detail"][0]["msg"]


def test_the_reassurance_is_only_given_when_true(app_env, monkeypatch):
    _, client = app_env
    assert client.get("/api/system/status").json()["secret_store"] == {"secure": False, "name": None}
    windows = type("WinVaultKeyring", (), {"__module__": "keyring.backends.Windows"})()
    monkeypatch.setattr(keyring, "get_keyring", lambda: windows)
    assert secrets.store() == {"secure": True, "name": "Windows Credential Manager"}
    plain = type("PlaintextKeyring", (), {"__module__": "keyrings.alt.file"})()
    monkeypatch.setattr(keyring, "get_keyring", lambda: plain)
    assert not secrets.store()["secure"]


def test_every_password_field_says_where_it_is_kept():
    for f in (ROOT / "frontend" / "src").rglob("*.tsx"):
        text = f.read_text(encoding="utf-8")
        assert 'type="password"' not in text or "<SecretNote" in text, f.name


def test_app_key_order(app_env, tmp_path, monkeypatch):
    import sys
    app, _ = app_env
    key = app.state.pool.provider._key
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert key() is None
    (tmp_path / "opensubtitles.key").write_text("built-in\n", encoding="utf-8")
    assert key() == "built-in"
    secrets.set_secret(opensubtitles.SERVICE, "api-key", "own")
    assert key() == "own"
    monkeypatch.setenv(opensubtitles.KEY_ENV, "env")
    assert key() == "env"


@pytest.mark.parametrize("name", [".gitignore", "scripts/build-installer.ps1"])
def test_the_built_in_key_is_not_uploaded(name):
    text = (ROOT / name).read_text(encoding="utf-8")
    assert "*.key" in text if name == ".gitignore" else "opensubtitles.key" in text
