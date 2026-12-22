# Architecture (Part A: media optimiser)

## Overview

```text
Browser (React UI, polls the API)
   │  HTTP, 127.0.0.1:7979 by default
   ▼
FastAPI app  ── serves /api/* and the built UI (frontend/dist)
   │
   ├── Scanner (thread per library scan)
   │     walk authorised folder → skip incomplete/unstable/links-outside → FFprobe (cached by size+mtime)
   │     → naming (title/series/season/episode) → rules (eligibility + size estimate) → SQLite
   │
   ├── Job queue (SQLite table `jobs`; unique index stops duplicate live jobs)
   │
   ├── WorkerPool (N CPU + M GPU threads)
   │     claim job → re-check source → probe → HandBrakeCLI (child process, low priority, progress parsed)
   │     → verify (FFprobe comparison + FFmpeg decode) → protection mode:
   │         dry_run │ manual_approval → Review Required │ auto_recovery │ auto_replace │ separate_output
   │
   ├── SubtitleWorker (1 thread)
   │     read audio + text tracks once with FFmpeg → ffsubsync (child process) → judge → protection mode
   │
   └── Replacer (journaled, recoverable swap; see below)

Data dir (outside the source tree):  mediaopt.db · journal/ · work/ · logs/ · tools/
```

## Components

| Module | Responsibility |
|---|---|
| `config.py` | Settings, data-dir resolution (`%PROGRAMDATA%\MediaOptimizer` for the installed program, `%LOCALAPPDATA%` from source, XDG on Linux, or `MEDIAOPT_DATA_DIR`) |
| `tray.py`, `service.py` | The two ways the installed program runs: started by the icon next to the clock, or as a Windows service |
| `movein.py` | Moves the data of the older "my account" copy into the installed app; changes drive letters to network addresses |
| `db.py` | SQLite (WAL), versioned forward-only migrations |
| `paths.py` | Authorised-folder checks, symlink/junction escape prevention, incomplete-download detection |
| `engines/ffprobe.py` | Run ffprobe, normalise streams; HDR10/HDR10+/HLG/Dolby Vision detection; flags damaged files |
| `engines/handbrake.py` | Find HandBrakeCLI, parse version + encoder list, test-encode hardware encoders, build commands, parse progress, read GUI preset exports |
| `engines/verify.py` | Output checks: duration, streams, audio/subtitle/chapter counts, HDR kept, resolution, smaller, threshold, FFmpeg decode (full or sampled) |
| `engines/subsync.py` | Run ffsubsync on the audio only, parse its result, decide: in sync, shift or needs review |
| `subfetch.py`, `providers/base.py` | Pick a subtitle that fits the speech; what every subtitle source has in common |
| `providers/opensubtitles.py`, `subsource.py`, `plexsubs.py` | The subtitle sources |
| `secrets.py` | Account details in the system credential store |
| `subtracks.py` | Synced subtitle copies added to a converted file |
| `subtitles.py` | Find sidecar and embedded subtitles, sync queue, approve/reject, safe writing |
| `profiles.py` | Built-in constant-quality profiles; encoder choice (GPU only after a passing test encode) |
| `rules.py` | Eligibility (DV → review, HDR needs 10-bit, already optimised, size/savings thresholds) and size estimate |
| `scanner.py` | Library walk, cache, missing-file detection, stats |
| `jobs.py` | Queue operations, ordering (priority then position), restart recovery |
| `worker.py` | The 16-step safe pipeline from spec §12 |
| `replace.py` | Journaled replacement and crash recovery |
| `api/app.py` | REST API + static UI |

## Safe replacement (spec §12)

1. Store the verified output's SHA-256 digest with the job. Verify size, modification time and file identity across the verification step. A pending job without this digest needs a fresh conversion.
2. Stage a uniquely named copy beside the original, or rename the waiting file when it is already there. Compare its digest with the recorded value and check the original's size and modification time. Refuse an existing original backup.
3. Record the swap in `journal/<id>.json`. Rename the original to a unique backup, then move the staged file to the final path. Check the final size and digest before disposing of the backup. A failed live swap restores the backup even when the original and final path are identical.
4. In recovery mode, move the original to the recovery folder. In deletion mode, try to remove it. Record the outcome in SQLite before clearing the journal. A locked original stays pending. On startup the app rechecks the final file before retrying. Older journals without a digest retain the backup.
5. If a folder is unavailable or file identity is ambiguous, preserve the journal and report the failure. A job interrupted before its journal was created returns to review only if its original matches and its waiting output passes the digest check. Otherwise it moves to History for inspection.

Schema 13 adds `verified_sha256`, `replacement_state` and `recovered_bytes` to jobs. The dashboard separates the difference in file sizes from confirmed savings. Only a deleted original without other hard links contributes to space freed. Retained copies, pending deletions and prior versions with unknown outcomes contribute no confirmed savings. The app does not track subsequent manual deletion of recovery files.

**Hardlinks:** the new file is a new inode renamed over the path, so a hardlinked copy (for example one still seeding in qBittorrent) is never modified. The UI marks hardlinked files and the result message explains that space is only freed once the other link goes.

## First start and the folder picker

`Welcome.tsx` opens by itself while there are no libraries and the setting `welcome_done` is not set. Finishing or cancelling sets it. A browser cannot show the folders of the computer the app runs on, so `POST /api/folders` lists drives and folder names; it never lists files. It is a POST with a JSON body so that another site cannot make this computer open a network path. Relative paths and `..` are refused. Likely folders ("Movies", "TV Shows") are searched on local drives only. A folder with separate movie and TV folders inside is added as two libraries.

## Asking before converting

Every Convert button opens `ConvertDialog.tsx`; only its Start button posts to `/api/queue`. The dialog asks `POST /api/queue/preview` what the same request would do: sizes, files that are left out and why, where the new file goes, and a rough time when videos of that size were converted before with the same encoder and speed.

* **Custom settings.** Settings made on the Convert screen are checked like a profile and stored in `once_settings`; the job's profile is then `once_<id>`. Equal settings share one row. They are not listed as profiles and cannot be edited. A preview stores nothing.
* **Format.** A job stores its profile with the format added, such as `balanced@av1`. `profiles.py` derives that profile: the same choices, with the quality moved to the scale of the other encoder and, for H.264, 8-bit colour. HDR videos, Dolby Vision included, are never converted to H.264. Libraries store plain profiles only; a custom profile can have any format.
* **Graphics card or processor** is the job's `hardware`. The card is offered only if its encoder for that format passed the graphics test.

## Waiting for approval

Since 0.1.7.11, Windows review jobs can reuse the destination check. A read handle open from the start of the copy check prevents ordinary writes while allowing reads and renames. The worker retains up to 128 such handles in memory. At each rename it compares the saved digest, volume and file IDs, size, last write time and single-link status using open handles. For the final name it denies renames until the backup decision is complete. Reject requests deletion through a handle to that same file. Protection requires a filesystem that honors Windows sharing and stable file IDs. It cannot detect out-of-band storage corruption.

After shutdown, eviction, lost protection or an unsupported operation, a full read is required. A fresh check of the staged file can itself be reused for the final name if protection holds. Recovery always uses the saved digest and a full read. Handles never enter the journal or database.

A job converts and checks the file in the working folder. With manual approval the result is then copied next to the original, compared byte by byte, and named with the converted ending. Until the decision, scans and the folder watcher skip it (`jobs.pending_outputs`). Approval uses the journalled replacement described above. Rejection deletes the waiting file only if its contents still match. A changed or older unverified file remains in place. If the library folder is read-only, the waiting file stays in the working folder.

`POST /api/jobs/ID/open` shows a job's file in Explorer or plays it. The request names a job and never a path, only video files are opened, and it is refused in the service, which has no desktop. There the page offers to copy the path.

## Files already converted

A converted file is never offered or queued again by itself, whatever the profile. `converted.py` looks for, in this order:

1. **The record** in the database: `converted_at` and `converted_with`, cleared when a different file takes the same path.
2. **A tag in the file**, read by every scan: `MEDIAOPT_CONVERTED=DATE; PROFILE`. It survives renaming, moving and reinstalling. MP4 has no free tags, so there it is added to the comment. Writing it copies the converted file once in the temporary folder, before verification. If that fails, the conversion goes on without the tag.
3. **The name**: the ending chosen in Settings (default ` - converted`), the default ending, or the older `.optimized`. The original next to such a copy counts as converted too.

When an original is replaced, its name stays the same, because subtitles, Radarr, Sonarr and Plex go by the name. Queueing a converted file by hand returns it under `converted`; the page asks, and sends `convert_again` after a yes.

## Batches

`GET /api/batch` judges every known file with one profile or with each library's own, from the last scan. It reads no media. The page groups the result by format, picture size and HDR. Files whose result was turned down before with the same profile are left out. If the temporary folder has no room for the next file, the job goes back to the queue and processing pauses.

## Watching for new files

Off by default, per library (`watcher.py`). Two settings: *Watch this folder for new files* and *Optimize new media automatically*. With only the first, new files are analysed and listed but not queued.

* **Two ways to notice a file.** watchdog change notifications, plus a rescan every 15 minutes (setting `watch_rescan_minutes`) for network shares, where notifications are unreliable, and for files that arrived while the app was off.
* **Baseline.** The first complete scan after watching is switched on records what is already there. Only files that appear or change after that are new, so switching it on never queues a whole library.
* **Finished files only.** A non-empty file must keep the same size and modification time for the library's settle time (2 minutes by default). On Windows, the watcher permits shared readers and waits for writers or exclusive locks. It keeps newer events that arrive during a probe.
* **Never our own files.** Files marked as converted, the recovery and working folders, and a file just put in place by a job do not count as new. A different file that replaces an optimised one, such as an upgrade, does.

The usual rules and protection mode still apply to queued files.

## Radarr and Sonarr

Set up per app on the Settings page. Code: `integrations.py` (settings, background thread), `providers/arr.py` (API v3), `metadata.py` (names), `pathmap.py` (folders), `api/integrations.py` (routes).

* **Folders.** The server may see `/movies` where this computer sees `M:\Media\Movies`. Each root folder is matched once; the match is only text, and every incoming path must still end up inside a library.
* **Names.** Titles, years and episode numbers are read on set-up, every 12 hours and from webhook messages. They are stored in `arr_items` and override guesses from file names.
* **Webhook.** `POST /api/webhooks/radarr|sonarr` with HTTP Basic and a generated password. An import or upgrade (both arrive as `Download`) hands the file to the watcher, which still waits for the settle time and follows *Optimize new media automatically*. The app listens on this computer only, so a server elsewhere cannot reach it; folder watching covers that.
* **After a replacement** the app sends `RescanMovie` or `RescanSeries`. Replacements within 30 seconds become one request. Failures are retried after 1, 5 and 30 minutes and never affect the job. Waiting requests are lost if the app is closed.

## Plex and Jellyfin

Same connection code as above, with clients in `providers/mediaserver.py`.

* **Folders with other names.** A server knows `H:\Media\Movies`, this computer `M:\Media\Movies`. `Integrations.match_folders` finds the pair for Plex: a file with the same name, size and folders below the root in both places gives it, and the folders next to it follow if they exist here. It runs after *Test connection*, when the folders are shown, and when a search or a refresh finds no Plex folder for a path. It only adds pairs; one entered by hand stays. Two folders of a server cannot be matched to one folder here. For Jellyfin, Radarr and Sonarr the pair is entered by hand.
* **After a replacement** only the file's folder is refreshed: Plex `POST /library/sections/{key}/refresh?path=`, Jellyfin `POST /Library/Media/Updated`.
* **Pause while someone is watching** (off by default). Sessions are read every 20 seconds. Video that is playing counts; paused video and music do not. Running HandBrake processes are suspended and continue where they were, and no new job starts. If a server cannot be reached, conversions go on.

## Processing settings

Worker counts (0 to 8 each), processing hours, the decode check and the graphics encoder test are on the Settings page. Worker counts apply at once; a busy worker finishes its job before it is retired. The graphics test uses a clip generated by FFmpeg, not the user's media.

## Subtitle sync

The scanner records sidecar files (`.srt`, `.ass`, `.ssa`, `.vtt` sharing the video's name) and embedded tracks in `subtitles`. Image tracks (PGS/VobSub) are only flagged. Syncing is started by the user.

* **Audio only.** ffsubsync's default detector prefers subtitles embedded in the video, which would compare a bad track with itself. We extract the audio track in the subtitle's language (else the default track) to a temporary WAV and use that.
* **Wrong-subtitle check.** ffsubsync always finds a "best" offset, even for another film. After syncing, the start, middle and end are each aligned again on their own; all three must agree within 0.5 s. Otherwise, or with fewer than 10 lines, an offset over 120 s, or a speed change over 5 %, the subtitle is marked *needs review* and left alone.
* **Real speech.** Tried on one feature film (2026-12-15): copies moved by +3 s and -7 s, or sped up by 25/24 and 25/23.976, came back within 0.03 s of the original. An arbitrary 1.04 speed change, unrelated timing, and cuts of 2 s and 30 s in the middle were all marked *needs review*. The `auditok` detector failed on this film even for the correct subtitle, so keep `webrtc`.
* **Small shifts** under 0.25 s count as already in sync.
* **Writing.** Sidecars are replaced through the Replacer, and the original always goes to the recovery folder (also in `auto_replace`). Embedded tracks are never changed: the result is a new `NAME.LANG.srt`. Embedded ASS/SSA that is already in sync also gets a plain SRT copy, because Plex often re-encodes the video to show styled subtitles. `separate_output` writes `NAME.synced.srt`; `dry_run` writes nothing.
* **Locking.** A video is never replaced while its audio is being read.

States: `found → queued → syncing → in_sync | needs_review | reported (dry run) | review_required → applying → synced`, plus `rejected`, `failed` and `image`. Interrupted work is queued again on start-up.

### Synced tracks during conversion

With the library setting *Add synced subtitle tracks during conversion* (on by default), a job first compares text subtitles with the speech (`subtracks.py`): the tracks that will be kept, and the sidecars, when they are in the user's languages or have no language tag. This reads the whole source once more before the encode, which takes long for a large file. `jobs.progress` and `eta_s` follow ffmpeg's `-progress` report during it (the reading counts as 90%), and `POST /api/jobs/{id}/skip-subtitle-check` ends it: what was finished is kept, the rest is marked as skipped. Each subtitle that is off and passes the checks above gets a corrected SRT copy, added to the converted MKV after the original tracks: same language, the original name plus "(synced)" (or "Synced" when it had none), not default, not forced. Original tracks are never changed, and nothing is burned in. Subtitles that are in sync or fail the checks add nothing. The job message has one result per subtitle, and verification requires exactly the original tracks plus the added ones. If syncing or adding fails, the conversion continues without the extra track.

### The check on the Convert screen

The screen counts how the subtitles of the chosen videos are stored (text, styled, picture or none) and offers *Check subtitles while converting*, ticked by default. The choice is stored with the job (`jobs.check_subtitles`) and replaces both subtitle settings of the library for that conversion: on means syncing, and also looking on OpenSubtitles if an account is set up; off means neither. Jobs the app queues by itself have no choice stored and follow the library. The job message gets a `Subtitle check:` line in plain words (`subtracks.summary`), shown on the Review page; the details are in the job log.

### Downloading missing subtitles

Off by default, per library, unless chosen for a single conversion as above. A wanted language counts as missing when the video has no full text subtitle in it, embedded or sidecar; picture subtitles and forced-only tracks do not count, and an untagged subtitle is assumed to be the wanted one. `subfetch.py` asks `providers/opensubtitles.py` for candidates (exact file hash, then IMDb/TMDb ID found in the path, then title), downloads them one at a time up to the per-title limit, and keeps the first that passes the sync checks. If none fits, nothing is added and the result lists each candidate's score. Conversions add the pick as a track named "English (OpenSubtitles, synced)"; the Sync subtitles action saves `NAME.eng.srt` under the library's protection mode. See [OPENSUBTITLES.md](OPENSUBTITLES.md).

## Dolby Vision and HDR10+

`engines/dynamic_hdr.py`. Both are data for each frame, next to the picture. `plan` decides before the conversion what happens to them:

* **Processor encoders** (x265, SVT-AV1, 10 bit): HandBrake passes them on.
* **Graphics cards:** HandBrake leaves them out. `Extraction` copies them out of the original while HandBrake runs: one ffmpeg feeds dovi_tool and hdr10plus_tool. `inject` then puts them into the finished MKV: take out the H.265 stream, add HDR10+, add Dolby Vision, and let mkvmerge build the file again with the old times, colour values, sound, subtitles and chapters. HandBrake skips frames it cannot decode; `skipped` finds them by their times and leaves their data out. If the frames still do not match, the job fails. Black bars are not cut off, because Dolby Vision says where the picture is.
* **Not possible** with a graphics card for AV1, MP4, a smaller picture or an original that is not H.265. The job goes on, and the Convert and Review pages say what is lost.
* Profile 7 becomes 8.1. Profile 5 has no normal HDR picture and is refused.

`verify.py` reads the new file at the start and halfway, and fails the job if something that should be there is missing. The setting `keep_dynamic_hdr` (default on) reaches the code through `profiles.get`. The scan stores Dolby Vision but not HDR10+, which only shows in the frames.

## Job states

`queued → preparing → converting → verifying → (review_required →) replacing → completed`
plus `failed`, `rejected` (verification said no, original kept) and `cancelled`.
Interrupted encodes restart from the beginning; the queue itself is restored exactly.

## Choices and why

| Area | Choice | Reason |
|---|---|---|
| Backend | Python 3.11+ / FastAPI / SQLite | Spec's suggestion; simple subprocess control on Windows and Linux; packs into a single folder with PyInstaller or embeddable Python. .NET was the main alternative (Arr apps, Compressarr and Optimisarr use it) and remains viable if we later want tighter Windows-service integration. |
| Workers | Threads + `subprocess.Popen` | HandBrake does the heavy work in its own process; threads only wait on pipes. Avoids asyncio subprocess quirks on Windows. |
| Live updates | Polling every 1-3 s | Simple and robust. SSE is planned for the queue page. |
| Frontend | React + TypeScript + Vite + Tailwind v4 + lucide-react | As in the spec. shadcn/ui and Recharts can be added when the design template arrives; current components are small and replaceable. |
| Windows service | pywin32 in the packaged program | See DECISIONS.md, "Windows package". |
| Icon next to the clock | pywin32 (`win32gui`) | Already in the package, so no further library. |
| Network exposure | Localhost only; refuses non-local bind without an explicit override | Authentication not built yet (spec §31). |

## Not built yet (see ROADMAP.md)

custom profiles and preset import UI, storage-target automation, authentication, HandBrakeCLI auto-download, SSIM/VMAF, per-job log viewer.

## Find subtitles and subtitle tracks

*Find subtitles* (details panel, Subtitles page, Convert screen) asks the sources that are on and ready, in the order set in Settings. `SubtitleWorker.search` keeps the last 20 answers in memory; `add` stores the chosen candidate and the next best ones in `subtitles.request`. The worker downloads them one by one, up to the limit per title, until one passes the sync check, and saves it as `Movie.en.srt` (`.forced` or `.sdh` where that applies, `.added` if the name is taken). It never replaces a file. A forced subtitle with too few lines to compare is saved and marked as unchecked.

A new source is one class (see the top of `providers/base.py`) plus its place in `WorkerPool.subtitle_order`. Found subtitles are sorted by `best_first` in `base.py`: names that fit the file before high scores, and releases for another language last. Only text subtitles are offered. `automatic = False` keeps a source out of conversions: Plex has to add a subtitle to the film before it can be read, so it is only used when the user asks. Afterwards the app restores the earlier subtitle choice in Plex and removes the added copy, or says that this failed.

With *Also add it as a track* (`subtitles.embed`), the next conversion to MKV adds the saved file as "English (synced)", never as default.

Which existing tracks a converted file keeps is `jobs.subtitle_tracks` (JSON) or else `libraries.subtitle_tracks`. `tracks.decide_subtitles` holds the rules: forced tracks go only when unticked by hand, and the last subtitle in a language stays unless a full one in that language is added or the user agreed. The mode `languages` keeps the user's languages, tracks without a language tag and forced tracks; a file with nothing in those languages keeps all its tracks. The Convert screen sends `auto`: `tracks.subtitle_choice` turns it into `languages` for each video with more than 6 subtitle tracks, unless its library says otherwise, and into the library's setting for the others. Jobs the app queues by itself follow the library. If tracks were left out for new ones and adding those fails, the job fails and the original stays.

### Progress of a job

`jobs.progress`, `eta_s` and `message` describe the current step, not the whole job; each step starts again at 0, and 0 means "busy, nothing counted yet". Long steps get a function from `WorkerPool._shows` and call it with the part done, the seconds left and a line of text. It writes at most once a second and raises when the job was cancelled.

`jobs.steps` keeps when each step began and ended. `jobs.begin_step` ends the step before; `set_status` ends the last one when the job stops running. Waiting for the approval is not counted.

### Names of subtitle tracks

Often only a track's name says what it is: "LA FRC" is Latin American Spanish, forced. Matroska keeps it in `title`, MP4 in `name`; `ffprobe.py` reads both, with the hearing-impaired and commentary flags. `GET /api/media/{id}` reads the names again, once, for MP4 files scanned before this. `SubtitleTracks.tsx` turns names and flags into labels. "FRC" counts as forced in the labels only: the "my languages plus forced" choice still goes by the flag or the word "forced".

### Live graphs

`sysload.py` answers `GET /api/system/load` from Windows performance counters (pywin32) and the NVIDIA driver's own library (`nvml.dll`, through ctypes), so there is no extra package. It answers with the last 60 seconds, measured every 2 seconds, and goes on for 3 minutes after the last question, so the graphs have no gap when you come back to the page. `LiveStats.tsx` asks every 2 seconds while its page can be seen. Network drives are the "SMB Client Shares" counters. Parts that cannot be read are null and their card is left out. The processor's temperature is left out: Windows gives it to no normal program.

### Overview and many videos at once

The Subtitles page opens on an overview from `suboverview.py`. It reads only the database and puts every scanned video in one group for one of the user's languages (setting `subtitle_languages`, a list; the first is the main one): only picture subtitles, none, text that was not checked, or checked.

*Find text subtitles for all* (`subbulk.py`) adds one row per video whose `request` is a JSON object. The search happens when its turn comes, before the video is read. Subtitles chosen by hand go first. A source without downloads left, with a refused sign-in, or with three failures in a row is not asked again; when none is left the rest is dropped and can be tried later. Videos that were searched without success are left out of the next run. *Check timing of all* compares only the tracks in that language.

## Running the installed program

There are two programs with the same code. `MediaOptimizer.exe` is the app, the service and the helper that syncs subtitles. `MediaOptimizerTray.exe` has no console window and shows the icon.

* **When I sign in.** `HKCU\...\Run` starts the tray program, which starts `MediaOptimizer.exe run` in a hidden console and keeps a pipe to its input. Closing the pipe ends the app in good order, also when the tray program crashes. If the app ends by itself it is started again, at most three times in ten minutes. A mutex per port and sign-in keeps it to one icon.
* **Background service.** The tray program notices it through `/api/system/status` and then only opens and pauses it.
* Changing between them runs `MediaOptimizer.exe mode service|signin` with administrator rights. It is started from the icon and not from the web page, so a page can never ask for those rights.
* Both use one data folder, writable for the service account and for the person who installed it.
* When merging older installations, service job IDs stay fixed. Imported IDs move above the service range, and the job paths and journals follow the imported files. A temporary SQLite table holds the journal map until publication finishes, so a restart can complete that step.
* Path matching expands mapped drives to their full network folders before comparing components. The longest matching folder wins, including drives mapped below a share root.
* A library added by drive letter is stored by its network address if that opens, so that it also works for the service. Database changes for service mode wait for elevation. Pending journals must be resolved before remapping.
* If two installations have unfinished conversions for the same path, both jobs are held for inspection. Before replay, the worker matches each journal to library records and checks the current root. History can acknowledge manual recovery after the video is restored and backup and staging paths are clear.
* All launch modes restrict the server to loopback. The HTTP layer checks local hostnames, browser origins and cross-site requests. See [Security](SECURITY.md) for the local trust boundary.
