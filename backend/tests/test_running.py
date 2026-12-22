"""Running while signed in (tray.py), or as a service: one data folder, started and stopped in good order."""
import os
import re
import socket
import subprocess
import sys
import time

import pytest
from conftest import ROOT

from mediaopt import config, folders

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


@pytest.fixture
def runner(tmp_path, monkeypatch):
    from mediaopt import tray
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    for k, v in {"MEDIAOPT_DATA_DIR": tmp_path / "data", "MEDIAOPT_PORT": port, "MEDIAOPT_NO_WORKERS": 1,
                 "PYTHONPATH": ROOT / "backend"}.items():
        monkeypatch.setenv(k, str(v))
    r = tray.Runner(config.Settings(), [sys.executable, "-m", "mediaopt", "run"])
    yield r
    r.stop()


@windows
def test_start_pause_and_stop(runner):
    from mediaopt import tray
    assert runner.status() is None
    runner.start()
    s = runner.wait_until_ready()
    assert s and not s["service"] and s["can_open_files"]
    assert tray.summary(s) == "nothing to convert"
    runner.pause(True)
    assert tray.summary(runner.status()) == "paused"
    runner.pause(False)
    assert not runner.status()["paused"]
    p = runner.process
    began = time.monotonic()
    runner.stop()
    assert p.returncode == 0 and time.monotonic() - began < 20  # in good order, not by force
    log = (config.Settings().logs_dir / "app.log").read_text(encoding="utf-8")
    assert "Uvicorn running" in log and "Application shutdown complete" in log


@windows
def test_the_app_ends_when_the_icon_disappears(runner):
    runner.start()
    assert runner.wait_until_ready()
    p = runner.process
    os.close(os.dup(p.stdin.fileno()))  # another handle changes nothing
    assert p.poll() is None
    p.stdin.close()  # what Windows does when the other program is killed
    assert p.wait(30) == 0


@windows
def test_started_again_but_not_for_ever(runner):
    runner.command = [sys.executable, "-c", "raise SystemExit(1)"]
    runner.start()
    assert runner.wait_until_ready(20) is None  # gives up at once when the program ended
    for _ in range(3):
        runner.process.wait()
        assert runner.restart_if_ended()
    runner.process.wait()
    assert not runner.restart_if_ended()


@windows
@pytest.mark.parametrize("requested", [True, False])
def test_delayed_start_opens_once_if_requested(monkeypatch, requested):
    from unittest.mock import Mock

    from mediaopt import tray

    icon = tray.Tray.__new__(tray.Tray)
    icon.window, icon.busy, icon._stop = 1, False, Mock()
    icon._stop.wait.side_effect = [False, False, False, True]
    icon._stop.is_set.return_value = False
    icon.runner = Mock()
    icon.runner.status.side_effect = [None, {"workers_running": True}, {"workers_running": True}]
    icon._shown, icon.last, icon.startup_failed = False, None, False
    icon.pending_open = requested
    icon.startup = Mock() if requested else None
    icon.runner.progress = ("A movie", 512, 1024)
    opened = []
    monkeypatch.setattr(tray.os, "startfile", opened.append)
    monkeypatch.setattr(tray.win32gui, "PostMessage", lambda *_: icon._refresh())
    if requested:
        icon._request_open()
        icon._request_open()
        assert not opened
        assert icon.startup.show.call_count == 2
    icon.watch()
    assert len(opened) == int(requested)
    assert not icon.pending_open


@windows
def test_repeated_launch_forwards_to_tray(monkeypatch, tmp_path):
    from mediaopt import tray

    monkeypatch.setenv("MEDIAOPT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(tray, "_already_running", lambda *_: None)
    monkeypatch.setattr(tray.win32gui, "FindWindow", lambda *_: 42)
    monkeypatch.setattr(tray.os, "startfile", lambda *_: pytest.fail("opened before ready"))
    messages = []
    monkeypatch.setattr(tray.win32gui, "PostMessage", lambda *args: messages.append(args))
    tray.main([])
    tray.main(["--quiet"])
    assert messages == [(42, tray._OPEN_REQUEST, 0, 0)]


@windows
def test_recovery_quit_requires_confirmation(monkeypatch):
    from unittest.mock import Mock

    from mediaopt import tray

    icon = tray.Tray.__new__(tray.Tray)
    icon.last, icon.startup_failed, icon.runner = None, False, Mock()
    icon.runner.progress = ("Test movie", 0, 10)
    monkeypatch.setattr(tray, "_ask", lambda *_: False)
    monkeypatch.setattr(tray.win32gui, "PostMessage", lambda *_: pytest.fail("closed during recovery"))
    icon._ask_quit()


@windows
def test_startup_window_tracks_bytes_and_hides_without_exit():
    from mediaopt.startup_window import StartupWindow, gui, wc

    popup = StartupWindow(f"MediaOptTest{os.getpid()}", gui.LoadIcon(0, wc.IDI_APPLICATION))
    try:
        popup.update(("Film & TV", 2**30, 4 * 2**30))
        assert "interrupted" in gui.GetWindowText(popup.heading)
        assert gui.GetWindowText(popup.detail) == "Film & TV"
        assert "25%" in gui.GetWindowText(popup.count)
        assert gui.SendMessage(popup.bar, wc.WM_USER + 8, 0, 0) == 25
        gui.SendMessage(popup.window, wc.WM_CLOSE, 0, 0)
        assert gui.IsWindow(popup.window) and not gui.IsWindowVisible(popup.window)
    finally:
        popup.destroy()


@windows
def test_recovery_pipe_from_real_child(runner, tmp_path, monkeypatch):
    from test_replacement_safety import _pending

    from mediaopt import jobs
    from mediaopt.db import Database

    monkeypatch.setenv("MEDIAOPT_NO_WORKERS", "0")
    settings = config.Settings()
    settings.ensure_dirs()
    db = Database(settings.db_path)
    db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES ('daily_update_checks','false')")
    jid, original, output = _pending(tmp_path, db)
    db.execute("UPDATE media_files SET title='A test movie'")
    jobs.set_status(db, jid, "replacing")
    db.close()
    runner.start()
    assert runner.wait_until_ready()
    assert runner.progress == ("A test movie", output.stat().st_size, output.stat().st_size)
    assert original.read_bytes() == b"original-Movie"


@windows
def test_summary():
    from mediaopt.tray import summary
    assert summary(None) == "not answering"
    assert summary({"counts": {"queue": 1}}) == "1 video in the queue"
    assert summary({"counts": {"queue": 2}, "held": "x"}) == "waiting"


@windows
def test_start_with_windows(monkeypatch):
    import winreg

    from mediaopt import tray
    base = r"Software\MediaOptimizerTests"
    monkeypatch.setattr(tray, "RUN_KEY", base + r"\Run")
    monkeypatch.setattr(tray, "APPROVED_KEY", base + r"\Approved")
    try:
        assert not tray.starts_with_windows()
        tray.start_with_windows(False)
        tray.start_with_windows(True)
        assert tray.starts_with_windows()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, tray.RUN_KEY) as k:
            assert winreg.QueryValueEx(k, tray.TITLE)[0] == tray._startup_command()
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, tray.APPROVED_KEY) as k:  # switched off in Task Manager
            winreg.SetValueEx(k, tray.TITLE, 0, winreg.REG_BINARY, bytes([3] + [0] * 11))
        tray.main(["--refresh-startup"])
        assert not tray.starts_with_windows()
        tray.start_with_windows(True)
        assert tray.starts_with_windows()
        tray.start_with_windows(False)
        tray.main(["--refresh-startup"])
        assert not tray.starts_with_windows()
    finally:
        for key in (r"\Run", r"\Approved", ""):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, base + key)
            except OSError:
                pass


def test_one_data_folder(monkeypatch):
    monkeypatch.delenv("MEDIAOPT_DATA_DIR", raising=False)
    monkeypatch.delenv("MEDIAOPT_SERVICE", raising=False)
    monkeypatch.setattr(config.sys, "platform", "win32")
    monkeypatch.setenv("PROGRAMDATA", "P")
    monkeypatch.setenv("LOCALAPPDATA", "L")
    assert config.default_data_dir().parts[0] == "L"
    monkeypatch.setattr(config.sys, "frozen", True, raising=False)
    signed_in = config.default_data_dir()
    monkeypatch.setenv("MEDIAOPT_SERVICE", "1")
    assert signed_in == config.default_data_dir() and signed_in.parts[0] == "P"


@windows
def test_the_service_account_is_known_beforehand():
    from mediaopt.service import NAME, _people_sids, _process_sid, _service_sid
    out = subprocess.run(["sc", "showsid", NAME], capture_output=True, text=True).stdout
    assert _service_sid() in re.findall(r"S-1-5-80-[\d-]+", out)
    assert _process_sid() in _people_sids()


@windows
@pytest.mark.parametrize("session_user", ["", "RunnerAdmin"])
def test_installer_needs_no_account_lookup_for_itself(monkeypatch, session_user):
    from mediaopt import service

    ts = service.win32ts
    info = {ts.WTSUserName: session_user, ts.WTSDomainName: "BUILD"}
    monkeypatch.setattr(ts, "WTSQuerySessionInformation", lambda server, session, key: info[key])
    monkeypatch.setattr(service.win32api, "GetUserNameEx", lambda fmt: r"build\runneradmin")
    monkeypatch.setattr(service.win32security, "LookupAccountName", lambda *_: pytest.fail("unexpected name lookup"))
    assert service._people_sids() == {service._process_sid()}


@windows
def test_installer_keeps_separate_interactive_user(monkeypatch):
    from mediaopt import service

    ts = service.win32ts
    info = {ts.WTSUserName: "viewer", ts.WTSDomainName: "LAB"}
    monkeypatch.setattr(ts, "WTSQuerySessionInformation", lambda server, session, key: info[key])
    monkeypatch.setattr(service.win32api, "GetUserNameEx", lambda fmt: r"LAB\admin")
    viewer = "S-1-5-21-100-101-102-103"

    def lookup(server, account):
        assert server is None and account == r"LAB\viewer"
        return service.win32security.ConvertStringSidToSid(viewer), "LAB", 1

    monkeypatch.setattr(service.win32security, "LookupAccountName", lookup)
    assert service._people_sids() == {service._process_sid(), viewer}


@windows
def test_wrong_mode_is_refused():
    r = subprocess.run([sys.executable, "-m", "mediaopt", "mode", "both"], cwd=ROOT / "backend", capture_output=True,
                       text=True)
    assert r.returncode and "usage" in r.stderr


def test_drive_letters_are_stored_as_network_paths(app_env, tmp_path, monkeypatch):
    """So that the same library still works after changing to the background service."""
    _, client = app_env
    real, isdir = str(tmp_path / "m"), os.path.isdir
    os.mkdir(real)
    os.mkdir(tmp_path / "n")
    share = r"\\nas\h"
    monkeypatch.setattr(folders, "my_drives", lambda: {real[0].upper(): share})
    body = {"name": "a", "kind": "movies", "root_path": real}
    if sys.platform == "win32":
        monkeypatch.setattr(os.path, "isdir", lambda p: str(p).startswith(share) or isdir(p))
        monkeypatch.setattr(os, "access", lambda *a: True)
        r = client.post("/api/libraries", json=body)
        assert r.status_code == 201 and r.json()["root_path"] == share + real[2:]
        assert client.post("/api/libraries", json=body).status_code == 409
        monkeypatch.setattr(os.path, "isdir", isdir)
    # A share that does not answer: the letter stays.
    r = client.post("/api/libraries", json={**body, "name": "b", "root_path": str(tmp_path / "n")})
    assert r.status_code == 201 and r.json()["root_path"] == str(tmp_path / "n")


def test_drives_are_saved_for_the_service(tmp_path):
    folders.save_drives(tmp_path, {"M": r"\\nas\h", "B": r"\\x\y"})
    assert folders.mapped_drives(tmp_path) == {"M": r"\\nas\h", "B": r"\\x\y"}


def test_the_notice_can_only_be_cleared(app_env):
    _, client = app_env
    assert client.put("/api/settings/moved_in", json={"value": "x"}).status_code == 400
    assert client.put("/api/settings/moved_in", json={"value": None}).status_code == 200


@windows
def test_data_folder_rights_for_unregistered_service(tmp_path, monkeypatch):
    from mediaopt import service

    monkeypatch.setenv("MEDIAOPT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "NAME", "MediaOptimizerUnregisteredTestService")
    security = service.win32security
    service._protect_data_folder()
    child = tmp_path / "data" / "fresh.txt"
    child.write_text("inherited")
    for _ in range(2):
        desc = security.GetFileSecurity(str(child), security.DACL_SECURITY_INFORMATION)
        acl = desc.GetSecurityDescriptorDacl()
        assert any(security.ConvertSidToStringSid(acl.GetAce(i)[2]) == service._service_sid()
                   for i in range(acl.GetAceCount()))
        service._protect_data_folder()
    assert child.read_text() == "inherited"


@windows
def test_data_folder_rights(tmp_path, monkeypatch):
    """The person signed in and the service may both write, so that changing between them needs no repair."""
    from mediaopt import service
    monkeypatch.setenv("MEDIAOPT_DATA_DIR", str(tmp_path / "d"))
    folder = tmp_path / "d"
    folder.mkdir()
    child = folder / "x.txt"
    child.write_text("existing data")
    tool = os.path.join(service.win32api.GetSystemDirectory(), "icacls.exe")
    subprocess.run([tool, str(child), "/inheritance:d"], check=True, capture_output=True)
    service._protect_data_folder()
    assert child.read_text() == "existing data"
    child.write_text("still mine")
    # Check the actual ACL even when Windows cannot display the account name.
    import ntsecuritycon as rights
    import win32security as security

    descriptor = security.GetFileSecurity(str(child), security.DACL_SECURITY_INFORMATION)
    acl = descriptor.GetSecurityDescriptorDacl()
    grants = {}
    for index in range(acl.GetAceCount()):
        (kind, _), mask, sid = acl.GetAce(index)
        if kind == security.ACCESS_ALLOWED_ACE_TYPE:
            key = security.ConvertSidToStringSid(sid)
            grants[key] = grants.get(key, 0) | mask
    modify = rights.FILE_GENERIC_READ | rights.FILE_GENERIC_WRITE | rights.FILE_GENERIC_EXECUTE | rights.DELETE
    for writer in {service._process_sid(), service._service_sid()}:
        assert grants[writer] & modify == modify
    assert "S-1-5-32-545" not in grants


@windows
@pytest.mark.parametrize("mode,steps", [("service", ["install", "start"]), ("signin", ["remove", "protect"])])
def test_mode_steps(monkeypatch, mode, steps):
    from mediaopt import service
    seen = []
    monkeypatch.setattr(service, "command", seen.append)
    monkeypatch.setattr(service, "_protect_data_folder", lambda: seen.append("protect"))
    service.change_mode(mode)
    assert seen == steps


@windows
def test_empty_drive_list_preserves_service_mapping(tmp_path, monkeypatch):
    from mediaopt import service
    from mediaopt.db import Database
    monkeypatch.setenv("MEDIAOPT_DATA_DIR", str(tmp_path))
    db = Database(config.Settings().db_path)
    db.close()
    before = {"T": r"\\example\share"}
    folders.save_drives(tmp_path, before)
    pending = tmp_path / "service-drives"
    pending.mkdir()
    folders.save_drives(pending, {})
    calls = []
    monkeypatch.setattr(service, "command", calls.append)
    service.change_mode("service")
    assert calls == ["install", "start"]
    assert folders.mapped_drives(tmp_path) == before


@windows
@pytest.mark.parametrize("service_now", [False, True])
@pytest.mark.parametrize("allowed", [True, False])
def test_changing_from_the_icon(monkeypatch, tmp_path, service_now, allowed):
    """Refusing the Windows question leaves everything as it was, and running."""
    from mediaopt import tray
    seen = []

    class FakeRunner:
        url = "x"

        def status(self):
            return {"service": True, "workers_running": True} if service_now and not allowed else None

        def start(self):
            seen.append("start")

        def stop(self):
            seen.append("stop")

        def wait_until_ready(self):
            return {"service": service_now != allowed, "workers_running": True}
    t = tray.Tray.__new__(tray.Tray)
    t.settings, t.runner, t.window, t._shown, t.busy = config.Settings(data_dir=tmp_path), FakeRunner(), 0, False, False
    t.startup, t.pending_open = None, False
    t.last = {"service": service_now}
    monkeypatch.setattr(tray, "_ask", lambda *a: True)
    monkeypatch.setattr(tray, "_tell", lambda text, *a: seen.append(text))
    monkeypatch.setattr(t, "balloon", lambda text: None)
    monkeypatch.setattr(tray, "write_network_paths", lambda s: seen.append("paths"))
    monkeypatch.setattr(tray, "_as_administrator", lambda a: seen.append(a) or allowed)
    monkeypatch.setattr(tray, "start_with_windows", lambda on: seen.append(f"startup {on}"))
    if not service_now:
        pending = tmp_path / "service-drives"
        pending.mkdir(exist_ok=True)
        (pending / "other.txt").write_text("prevents cleanup")
    t._change_mode()
    expected = {(False, True): ["stop", "mode service", "startup False"],
                (False, False): ["stop", "mode service", "start", "Nothing was changed."],
                (True, True): ["stop", "mode signin", "startup True", "start"],
                (True, False): ["stop", "mode signin", "Nothing was changed."]}
    assert seen == expected[service_now, allowed]
    assert t.is_service == (service_now != allowed) and not t.busy
