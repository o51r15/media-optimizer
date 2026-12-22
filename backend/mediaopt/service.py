"""Run as a Windows service, and install or remove that service.

``MediaOptimizer.exe service install|remove|start|stop`` (as administrator) is used by the
installer. Windows itself starts the service with ``service run``. ``MediaOptimizer.exe mode
service|signin`` (as administrator) is used by the installer and the tray icon to change how the
app runs; both ways share one data folder.

The service runs as its own account, ``NT SERVICE\\MediaOptimizer``, which has no more rights
than a normal user. Upgrades keep whatever account was chosen later in services.msc.
"""

from __future__ import annotations

import hashlib
import os
import struct
import subprocess
import sys
import threading
import time

import ntsecuritycon as rights
import pywintypes
import servicemanager
import win32api
import win32con
import win32file
import win32security
import win32service
import win32serviceutil
import win32ts
import winerror

from .config import Settings, cli_command, is_packaged
from .logfile import log_to_file

NAME = "MediaOptimizer"
DISPLAY = "Media Optimizer"
DESCRIPTION = "Shrinks a media library with HandBrake. Open http://127.0.0.1:7979 to use it."
ACCOUNT = f"NT SERVICE\\{NAME}"
STOP_SECONDS = 60
_ACCESS = win32service.SERVICE_ALL_ACCESS


class Service(win32serviceutil.ServiceFramework):
    _svc_name_ = NAME
    _svc_display_name_ = DISPLAY

    def __init__(self, args):
        super().__init__(args)
        self._server = None
        self._stopping = threading.Event()

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING, waitHint=STOP_SECONDS * 1000)
        self._stopping.set()
        if self._server:
            self._server.should_exit = True

    SvcShutdown = SvcStop

    def SvcDoRun(self):
        from .__main__ import make_server
        try:
            os.environ["MEDIAOPT_SERVICE"] = "1"
            settings = Settings()
            settings.ensure_dirs()
            log_to_file(settings.logs_dir / "service.log")
            self._server = make_server(settings)
            if self._stopping.is_set():
                return
            self._server.run()
            if not self._stopping.is_set():
                raise RuntimeError("the web server stopped unexpectedly")
        except (Exception, SystemExit) as e:  # uvicorn exits when the port is taken
            reason = f"{type(e).__name__}: {e}"
            print(f"The service stopped: {reason}")
            servicemanager.LogErrorMsg(f"{DISPLAY} stopped: {reason}. See service.log in the data folder.")
            os._exit(1)  # ending without a "stopped" report makes Windows apply the restart setting


def _wait(handle, wanted: int, seconds: int) -> None:
    end = time.monotonic() + seconds
    while win32service.QueryServiceStatus(handle)[1] != wanted:
        if time.monotonic() > end:
            raise RuntimeError("the service did not change state in time")
        time.sleep(0.5)


def _open(scm):
    try:
        return win32service.OpenService(scm, NAME, _ACCESS)
    except pywintypes.error as e:
        if e.winerror == winerror.ERROR_SERVICE_DOES_NOT_EXIST:
            return None
        raise


def _service_sid() -> str:
    """Windows derives it from the name, so it is known before the service exists."""
    parts = struct.unpack("<5I", hashlib.sha1(NAME.upper().encode("utf-16-le")).digest())
    return "S-1-5-80-" + "-".join(map(str, parts))


def _process_sid() -> str:
    """The current account may have a valid token but no resolvable name on a hosted runner."""
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        return win32security.ConvertSidToStringSid(sid)
    finally:
        token.Close()


def _people_sids() -> set[str]:
    """Include a different interactive user when an administrator approves setup for them."""
    users = {_process_sid()}
    here = win32ts.WTS_CURRENT_SERVER_HANDLE
    session = win32ts.ProcessIdToSessionId(os.getpid())
    name = win32ts.WTSQuerySessionInformation(here, session, win32ts.WTSUserName)
    if name:
        domain = win32ts.WTSQuerySessionInformation(here, session, win32ts.WTSDomainName)
        account = f"{domain}\\{name}" if domain else name
        if account.casefold() != win32api.GetUserNameEx(win32api.NameSamCompatible).casefold():
            # Resolve before changing any permissions. Never silently omit a second user.
            sid = win32security.LookupAccountName(None, account)[0]
            users.add(win32security.ConvertSidToStringSid(sid))
    return users


def _protect_data_folder() -> None:
    """Keep explicit grants for custom service identities and remove legacy broad read access."""
    settings = Settings()
    settings.ensure_dirs()
    # On clean machines the service SID can be unmapped. Set permissions without resolving names.
    modify = rights.FILE_GENERIC_READ | rights.FILE_GENERIC_WRITE | rights.FILE_GENERIC_EXECUTE | rights.DELETE
    grants = {sid: modify for sid in {_service_sid(), *_people_sids()}}
    grants.update({"S-1-5-18": rights.FILE_ALL_ACCESS, "S-1-5-32-544": rights.FILE_ALL_ACCESS})

    def protect(path, root=False):
        # Open the entry itself. Refuse links and junctions in the elevated data tree.
        handle = win32file.CreateFile(
            str(path), win32con.READ_CONTROL | win32con.WRITE_DAC,
            win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE, None, win32con.OPEN_EXISTING,
            win32con.FILE_FLAG_BACKUP_SEMANTICS | 0x00200000, None)  # FILE_FLAG_OPEN_REPARSE_POINT
        try:
            file_info = win32file.GetFileInformationByHandle(handle)
            flags = file_info[0]
            if flags & win32con.FILE_ATTRIBUTE_REPARSE_POINT:
                raise OSError(f"Unexpected link in data folder: {path}")
            folder = flags & win32con.FILE_ATTRIBUTE_DIRECTORY
            if not folder and file_info[7] > 1:
                raise OSError(f"Unexpected hard link in data folder: {path}")
            info = win32security.DACL_SECURITY_INFORMATION
            desc = win32security.GetSecurityInfo(handle, win32security.SE_FILE_OBJECT, info)
            acl = desc.GetSecurityDescriptorDacl()
            if acl is None:
                acl = win32security.ACL()
            for index in reversed(range(acl.GetAceCount())):
                (kind, attrs), _, sid, *_ = acl.GetAce(index)
                if attrs & win32security.INHERITED_ACE:
                    if root:
                        acl.DeleteAce(index)
                elif kind == win32security.ACCESS_ALLOWED_ACE_TYPE:
                    key = win32security.ConvertSidToStringSid(sid)
                    if key in grants or key == "S-1-5-32-545":
                        acl.DeleteAce(index)
            inherit = win32security.OBJECT_INHERIT_ACE | win32security.CONTAINER_INHERIT_ACE
            acl.SetEntriesInAcl([{
                "AccessPermissions": mask, "AccessMode": win32security.GRANT_ACCESS,
                "Inheritance": inherit if folder else 0,
                "Trustee": {"TrusteeForm": win32security.TRUSTEE_IS_SID,
                            "TrusteeType": win32security.TRUSTEE_IS_UNKNOWN,
                            "Identifier": win32security.ConvertStringSidToSid(key)},
            } for key, mask in grants.items()])
            if root:
                info |= win32security.PROTECTED_DACL_SECURITY_INFORMATION
            win32security.SetSecurityInfo(handle, win32security.SE_FILE_OBJECT, info, None, None, acl, None)
            if folder:
                for child in path.iterdir():
                    protect(child)
        finally:
            handle.Close()

    protect(settings.data_dir, root=True)


def _install(scm, handle) -> None:
    command = subprocess.list2cmdline(cli_command("service", "run", gui=False))
    auto = win32service.SERVICE_AUTO_START
    if handle:
        win32service.ChangeServiceConfig(handle, win32service.SERVICE_NO_CHANGE, auto, win32service.SERVICE_NO_CHANGE,
                                         command, None, False, None, None, None, DISPLAY)
    else:
        handle = win32service.CreateService(scm, NAME, DISPLAY, _ACCESS, win32service.SERVICE_WIN32_OWN_PROCESS,
                                            auto, win32service.SERVICE_ERROR_NORMAL, command, None, False, None,
                                            ACCOUNT, None)
    win32service.ChangeServiceConfig2(handle, win32service.SERVICE_CONFIG_DESCRIPTION, DESCRIPTION)
    win32service.ChangeServiceConfig2(handle, win32service.SERVICE_CONFIG_DELAYED_AUTO_START_INFO, True)
    win32service.ChangeServiceConfig2(handle, win32service.SERVICE_CONFIG_FAILURE_ACTIONS, {
        "ResetPeriod": 86400, "RebootMsg": "", "Command": "",
        "Actions": [(win32service.SC_ACTION_RESTART, 60_000)] * 3})
    _protect_data_folder()


def _stop(handle) -> None:
    if win32service.QueryServiceStatus(handle)[1] == win32service.SERVICE_STOPPED:
        return
    try:
        win32service.ControlService(handle, win32service.SERVICE_CONTROL_STOP)
    except pywintypes.error as e:
        if e.winerror != winerror.ERROR_SERVICE_NOT_ACTIVE:
            raise
    _wait(handle, win32service.SERVICE_STOPPED, STOP_SECONDS)


def _run() -> None:
    servicemanager.Initialize(NAME, sys.executable)
    servicemanager.PrepareToHostSingle(Service)
    servicemanager.StartServiceCtrlDispatcher()


def change_mode(mode: str) -> None:
    """``signin``: without the service. ``service``: with it, and started."""
    if mode not in ("service", "signin"):
        sys.exit("usage: MediaOptimizer mode service|signin")
    if mode == "service":
        from . import folders, movein
        from .db import Database
        settings = Settings()
        pending = settings.data_dir / "service-drives"
        if any((settings.data_dir / "journal").glob("*.json")):
            raise RuntimeError("finish pending recovery before switching to the service")
        drives = folders.mapped_drives(pending)
        command("install")
        if drives and settings.db_path.exists():
            db = Database(settings.db_path)
            try:
                movein.use_network_paths(db, drives)
                folders.save_drives(settings.data_dir, drives)
            finally:
                db.close()
        command("start")
    else:
        command("remove")
        try:
            _protect_data_folder()
        except (OSError, pywintypes.error) as e:
            sys.exit(f"could not prepare the data folder: {e}")


def command(action: str) -> None:
    if action == "run":
        return _run()
    if action not in ("install", "remove", "start", "stop"):
        sys.exit("usage: MediaOptimizer service install|remove|start|stop")
    if action == "install" and not is_packaged():
        sys.exit("Only the installed program can be a service.")
    os.environ["MEDIAOPT_SERVICE"] = "1"
    try:
        scm = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_ALL_ACCESS)
        handle = _open(scm)
        if action == "install":
            _install(scm, handle)
        elif handle is None:
            print("The service is not installed.")
            if action == "start":
                sys.exit(1)
        elif action == "start":
            if win32service.QueryServiceStatus(handle)[1] != win32service.SERVICE_RUNNING:
                win32service.StartService(handle, None)
                _wait(handle, win32service.SERVICE_RUNNING, STOP_SECONDS)
        else:
            _stop(handle)
            if action == "remove":
                win32service.DeleteService(handle)
    except (pywintypes.error, RuntimeError, OSError) as e:
        sys.exit(f"service {action} failed: {getattr(e, 'strerror', None) or e}")
