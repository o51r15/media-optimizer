# Installing on Windows

Run `MediaOptimizer-<version>-setup.exe`. Python and Node.js are not needed. The setup is not signed yet, so Windows SmartScreen may warn about an unknown publisher.

It installs the program in `C:\Program Files\Media Optimizer` and adds **Media Optimizer** to the Start menu, which opens http://127.0.0.1:7979 in the browser. Settings and history are in `C:\ProgramData\MediaOptimizer`.

**How it runs.** Setup asks:

| | When I sign in (recommended) | As a background service |
|---|---|---|
| Runs | while you are signed in to Windows | whenever the computer is on |
| Opens | everything you can, also drives on another computer such as `M:`, without a password | local folders; other computers only after you give it a sign-in (see below) |
| Control | the icon next to the clock, perhaps behind the small arrow | the icon appears when you open it from the Start menu |

Right-click the icon to pause, quit, switch *Start with Windows* on or off, or change to the other way of running. Windows asks for permission for that last one. Libraries, settings and history stay; passwords and keys have to be entered again, because Windows keeps them separately for each account.

**First start.** A window asks where your movies and shows are, then what should happen to the originals, and starts scanning. Cancel closes it for good; *Run setup again* on the Settings page opens it again.

![The first-start window](images/first-start.png)

**HandBrakeCLI, FFmpeg and MKVToolNix.** With *Set up HandBrakeCLI, FFmpeg and MKVToolNix* ticked, setup checks system installations under Program Files and can ask WinGet for missing packages. The service requires machine-wide installations with their supporting libraries. Sign-in mode can also use your own programs on PATH. Older standalone copies in the app’s tools folder are no longer used. MKVToolNix is only needed to keep Dolby Vision and HDR10+ with a graphics card. If HandBrakeCLI or FFmpeg are still missing, the Dashboard shows the commands to run.

## Upgrading

Starting with 0.1.7.8, Media Optimizer checks [GitHub releases](https://github.com/Amazing-Earth/media-optimizer/releases) on startup when due and every 24 hours while the app or Windows service runs. The browser can be closed. A missed check runs at the next start. Restarts and multiple browser tabs share the last result, including failures. A banner shows the new version and a link to its GitHub release page. A green dot also appears on **Upgrade**.

Select **Upgrade** above the account and version, or under Application on System Status on narrow screens. Clear **Check GitHub daily** to disable scheduled checks. **Check now** works even with daily checks off and resets the 24-hour timer. The check ignores local builds, drafts and prereleases. Choose **Download on GitHub** to open the release page. Under **Assets**, select the Windows file ending in `-setup.exe`. Run it when your jobs have finished. A local build can be newer than GitHub.

Before upgrading, finish pending file recovery in History and preserve any staged files, journals and backups. Run the newer setup over the existing installation. It asks to close the app, replaces the program and starts it again. Settings, history and the way it runs are kept. A conversion that was running starts again from the beginning. Before the database changes structure, a copy is saved in `C:\ProgramData\MediaOptimizer\backups`; the last five are kept.

**Pending conversions.** A job created before content checks were introduced has no verified checksum. Dismiss it to keep both files and convert again for approval. If you have manually recovered a file, inspect it and preserve the backup elsewhere before choosing *Mark recovery resolved*. This stops automatic recovery for that job and leaves your files alone.

**From a version with "Media Optimizer (my account)".** Until 16 December 2026 that starter ran a second copy at http://127.0.0.1:7980, with its own settings. Setup makes one app of the two, at http://127.0.0.1:7979:

* Libraries, settings and history of the starter's copy move to `C:\ProgramData\MediaOptimizer`. If the background service was used too, both are put together; where they differ, the one used last counts. The Dashboard says what was done.
* Both databases are saved in the `backups` folder first, as `my-account-….db` and `service-….db`. The old one also stays in `%LOCALAPPDATA%\MediaOptimizer` under the name `mediaopt-moved-….db`.
* The background service is removed if you choose *When I sign in*.
* The starter is not needed any more and can be deleted.

Going back to an older version needs the matching backup: quit the app or stop the service, replace `mediaopt.db` with the copy, and delete `mediaopt.db-wal` and `mediaopt.db-shm` if they exist.

## Background service and media on another computer (NAS or server)

The service has its own Windows account, `NT SERVICE\MediaOptimizer`. That has two consequences:

1. **Mapped drives do not exist for it.** When you change to the service, libraries on a drive such as `M:` get their network address instead, such as `\\SERVER\h\Media\Movies`, and the folder picker offers your drives by it. To find an address yourself, run `net use` in a terminal.
2. **The other computer does not know its account**, so it usually refuses access. Let the service use an account that may open the share:
   1. Press Win+R, run `services.msc`, and open **Media Optimizer**.
   2. On the **Log On** tab choose **This account** and enter an account that exists on this computer and has access to the share, usually your own. A Windows PIN does not work here; use the password.
   3. Choose OK, then restart the service.

   The account that ran setup may already change the data folder. For a different account, give it *Modify* on `C:\ProgramData\MediaOptimizer`.

The service can use most folders on this computer, but not those inside `C:\Users\<name>`. If a library is reported as not accessible, give `NT SERVICE\MediaOptimizer` *Modify* on the folder, or change the account as above.

## Uninstalling

Use *Installed apps* in Windows Settings. It asks the tray to shut down and waits for the service to stop. If a console or another session keeps the program open, close that instance and retry. Uninstall removes the icon, its start with Windows, and the service. You are asked whether to delete settings, history and converted files still waiting for approval; the default is to keep them. Media and kept originals are never deleted. Saved passwords and keys stay in the Windows credential store.

## If it does not start

Read `C:\ProgramData\MediaOptimizer\logs\app.log`, or `service.log` there for the background service. The most common reason is another program, or a development copy of this app, using port 7979.

## Building the setup

Needs Python 3.12, Node.js and Inno Setup 6 (`winget install --id JRSoftware.InnoSetup`):

```powershell
.\scripts\build-installer.ps1
```

The result is in `build\installer`. `-AppOnly` builds only the program folder, without Inno Setup. `-Test` builds only a second setup that installs beside the real one, without administrator rights or a service, for trying things out; set `MEDIAOPT_DATA_DIR` and `MEDIAOPT_PORT` first and give it a folder with `/DIR=`. A key for OpenSubtitles can be built in, see docs/OPENSUBTITLES.md. `.github/workflows/installer.yml` does the same on GitHub once the project is there; it has not been run yet.
