import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HAVE_ENGINES = all(shutil.which(x) for x in ("HandBrakeCLI", "ffmpeg", "ffprobe"))


@pytest.fixture(autouse=True)
def safe_credentials(monkeypatch):
    """Never touch the real credential store, and never contact a subtitle site."""
    import httpx
    import keyring
    from keyring.backend import KeyringBackend

    class Memory(KeyringBackend):
        priority = 1

        def __init__(self):
            super().__init__()
            self.data = {}

        def get_password(self, service, username):
            return self.data.get((service, username))

        def set_password(self, service, username, password):
            self.data[service, username] = password

        def delete_password(self, service, username):
            if self.data.pop((service, username), None) is None:
                raise keyring.errors.PasswordDeleteError("not found")

    before, store = keyring.get_keyring(), Memory()
    keyring.set_keyring(store)
    monkeypatch.delenv("MEDIAOPT_OPENSUBTITLES_API_KEY", raising=False)

    def refuse(self, request):
        raise AssertionError(f"a test tried to reach {request.url.host}")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse)
    yield store
    keyring.set_keyring(before)


@pytest.fixture(scope="session")
def pristine_library(tmp_path_factory):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    out = tmp_path_factory.mktemp("pristine")
    subprocess.run([sys.executable, str(ROOT / "scripts" / "make_test_media.py"), str(out), "--seconds", "6"],
                   check=True, capture_output=True)
    return out


@pytest.fixture
def library(pristine_library, tmp_path):
    """A fresh, writable copy of the synthetic library for each test."""
    dst = tmp_path / "media"
    shutil.copytree(pristine_library, dst)
    return dst


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    from mediaopt.api.app import create_app
    from mediaopt.config import Settings

    s = Settings(data_dir=tmp_path / "data", start_workers=False)
    app = create_app(s)
    app.state.scanner.stable_seconds = 0
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        app.state.pool.hb = __import__("mediaopt.engines.handbrake", fromlist=["detect"]).detect()
        yield app, client
