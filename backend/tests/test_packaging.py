"""Upgrades, the packaged program's special cases, and the engine setup script."""
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import ROOT

from mediaopt import config, engines, secrets
from mediaopt import db as db_mod
from mediaopt.config import Settings
from mediaopt.db import MIGRATIONS, Database, NewerDatabase
from mediaopt.engines import subsync


def test_upgrade_backs_up_and_keeps_data(tmp_path, monkeypatch):
    path = tmp_path / "mediaopt.db"
    monkeypatch.setattr(db_mod, "MIGRATIONS", MIGRATIONS[:4])
    old = Database(path)
    old.execute("INSERT INTO libraries(name, kind, root_path) VALUES ('Films','movies','x')")
    old.close()
    assert not (tmp_path / "backups").exists()  # nothing to save on a first start
    monkeypatch.setattr(db_mod, "MIGRATIONS", MIGRATIONS)
    new = Database(path)
    assert new.one("SELECT name, auto_optimize a FROM libraries") == {"name": "Films", "a": 0}
    new.close()
    [backup] = (tmp_path / "backups").iterdir()
    assert backup.name.startswith("mediaopt-v4-")
    saved = sqlite3.connect(backup)
    assert saved.execute("SELECT name FROM libraries").fetchone() == ("Films",)
    assert saved.execute("SELECT MAX(version) FROM schema_version").fetchone() == (4,)
    saved.close()
    Database(path).close()  # an ordinary start makes no backup
    assert len(list((tmp_path / "backups").iterdir())) == 1


def test_only_recent_backups_are_kept(tmp_path, monkeypatch):
    path, folder = tmp_path / "mediaopt.db", tmp_path / "backups"
    monkeypatch.setattr(db_mod, "MIGRATIONS", MIGRATIONS[:1])
    Database(path).close()
    folder.mkdir()
    for n in range(8):
        f = folder / f"mediaopt-v0-{n}.db"
        f.write_bytes(b"")
        os.utime(f, (n, n))
    monkeypatch.setattr(db_mod, "MIGRATIONS", MIGRATIONS)
    Database(path).close()
    names = sorted(f.name for f in folder.iterdir())
    assert len(names) == 5 and names[:4] == [f"mediaopt-v0-{n}.db" for n in (4, 5, 6, 7)]


def test_older_app_refuses_a_newer_database(tmp_path):
    d = Database(tmp_path / "x.db")
    d.execute("INSERT INTO schema_version VALUES (999)")
    d.close()
    with pytest.raises(NewerDatabase):
        Database(tmp_path / "x.db")


def test_packaged_program_paths(tmp_path, monkeypatch):
    exe = tmp_path / "MediaOptimizer.exe"
    tool = tmp_path / "_internal" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    tool.parent.mkdir()
    tool.write_bytes(b"")
    monkeypatch.delenv("MEDIAOPT_WEB_DIR", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "_internal"), raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    assert engines.find_executable("ffmpeg") == str(tool)
    assert Settings(data_dir=tmp_path).web_dir == tmp_path / "_internal" / "web"
    seen = []
    monkeypatch.setattr(subsync, "_run", lambda cmd, *a: seen.append(cmd) or "")
    subsync._ffsubsync(["a", "b"], None)
    assert seen == [[str(exe), "--ffsubsync", "a", "b"]]


def test_embedded_packaged_program_paths(tmp_path, monkeypatch):
    root = tmp_path / "MediaOptimizer"
    py_exe = root / "python" / "python.exe"
    py_exe.parent.mkdir(parents=True)
    py_exe.write_bytes(b"")
    pyw_exe = root / "python" / "pythonw.exe"
    pyw_exe.write_bytes(b"")
    (root / config.MARKER).write_text('{"runtime":"embed","python":"3.12.10"}', encoding="utf-8")
    (root / "web").mkdir()
    bin_dir = root / "bin"
    bin_dir.mkdir()
    tool_name = "dovi_tool.exe" if os.name == "nt" else "dovi_tool"
    dovi = bin_dir / tool_name
    dovi.write_bytes(b"")
    (bin_dir / "opensubtitles.key").write_text("test-key-123\n", encoding="utf-8")

    monkeypatch.delenv("MEDIAOPT_DATA_DIR", raising=False)
    monkeypatch.delenv("MEDIAOPT_SERVICE", raising=False)
    monkeypatch.delenv("MEDIAOPT_WEB_DIR", raising=False)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(sys, "executable", str(py_exe))
    monkeypatch.setattr(config.sys, "platform", "win32")
    monkeypatch.setenv("PROGRAMDATA", "P")
    monkeypatch.setenv("LOCALAPPDATA", "L")

    assert config.is_packaged() is True
    assert config.app_root() == root.resolve()
    assert config.default_data_dir().parts[0] == "P"
    assert Settings().web_dir == root.resolve() / "web"
    assert engines.find_executable("dovi_tool") == str(dovi.resolve())
    assert secrets.built_in("opensubtitles") == "test-key-123"
    assert config.cli_command("run") == [str(py_exe), "-m", "mediaopt", "run"]
    if os.name == "nt":
        assert config.cli_command("tray", "--quiet", gui=True) == [str(pyw_exe), "-m", "mediaopt", "tray", "--quiet"]
    seen = []
    monkeypatch.setattr(subsync, "_run", lambda cmd, *a: seen.append(cmd) or "")
    subsync._ffsubsync(["a", "b"], None)
    assert seen == [[str(py_exe), "-W", "ignore::RuntimeWarning", "-m", "ffsubsync.ffsubsync", "a", "b"]]


def test_service_explains_mapped_drives(app_env, monkeypatch):
    _, client = app_env
    body = {"name": "m", "kind": "movies", "root_path": "Q:\\Movies"}
    assert "network address" not in client.post("/api/libraries", json=body).json()["detail"]
    monkeypatch.setenv("MEDIAOPT_SERVICE", "1")
    detail = client.post("/api/libraries", json=body).json()["detail"]
    assert "network address" in detail and "\\\\Server\\Share\\Movies" in detail


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_command_line():
    run = lambda *a: subprocess.run([sys.executable, "-m", "mediaopt", *a], capture_output=True, text=True,  # noqa: E731
                                    cwd=ROOT / "backend")
    assert run("--version").stdout.strip()
    assert "usage" in run("service", "explode").stderr
    assert "Only the installed program" in run("service", "install").stderr


@pytest.mark.skipif(not shutil.which("powershell"), reason="Windows PowerShell only")
def test_engine_setup_rejects_user_path_programs(tmp_path):
    """Runs the real script with a PATH that has only stand-in programs, and no winget."""
    mine = tmp_path / "mine"
    mine.mkdir()
    for name in ("HandBrakeCLI", "ffmpeg", "ffprobe"):
        (mine / f"{name}.exe").write_bytes(name.encode())
    script = (ROOT / "packaging" / "setup-engines.ps1").read_text(encoding="utf-8")
    # Pretend nothing is installed for all users, whatever this computer has.
    script = script.replace("$manager = Find-PackageManager", "$manager = $null")
    script = script.replace("if (Find-ForAllUsers $_)", "if ($false)")
    (tmp_path / "s.ps1").write_text(script, encoding="utf-8")
    system = Path(os.environ["SystemRoot"]) / "System32"
    env = {**os.environ, "PATH": f"{mine};{system};{system / 'WindowsPowerShell' / 'v1.0'}"}
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp_path / "s.ps1"), "-ToolsDir",
           str(tmp_path / "my tools")]
    r = subprocess.run(cmd, env=env, capture_output=True, text=True)
    assert not (tmp_path / "my tools").exists()
    assert r.returncode == 1 and "Gyan.FFmpeg: could not be installed" in r.stdout
