# 0.1.7.5 verification checklist

This follows the 19 December 2026 review of the 0.1.7.4 Windows build. It covers seven regressions plus all additional items in the written findings and the separate chat. See [test results](TEST_PLAN.md#windows-0175) and the [earlier checklist](REVIEW_0.1.7.4.md).

## Seven regressions

| ID | What changed | Verification |
|---|---|---|
| 1 | `WorkerPool.cancel` records cancellation while holding the worker lock and transaction. It releases both before resuming or terminating a child. | `test_cancel_releases_both_locks` inspects both boundaries from the process helpers. Two more cases cancel or stop at process creation. |
| 2 | Movie parsing recognizes years at separators and stops before dimension and resolution tags. The parent directory remains the fallback title. | Eight cases cover 1920x1080, 2048x1080, bracketed dimensions, release-group numbers and years within a title. |
| 3 | The picker stores the selected media ID together with the track indexes. A manual preview sends just that ID even when the original request was a series. A blocked single video still exposes the picker. | Headless Edge with a disposable API exercised two series. A two-episode series with one blocked item sent one ID. Deselecting PGS on an MP4-only item re-enabled Start. Neither check queued a job. |
| 4 | Extraction consults the cancellation or skip signal before fallback, including Windows exit code 1. Audio remains usable when one embedded subtitle fails. Truncated UTF-16 raises a subtitle error. Undefined legacy bytes are represented by replacement characters. | Simulated FFmpeg failure and cancellation, damaged text fixtures, real generated media and the subtitle skip test. |
| 5 | An unusable cached OpenSubtitles file is treated as a cache miss. Failures during cache lookup or download can advance to the next candidate. | Tests exercised a failed cache repair and two consecutive candidate read failures. No live account used. |
| 6 | Uninstall requests tray shutdown and waits for open processes. Test upgrades use the per-user uninstall record and skip old service shutdown. Service switching checks for journals before installation, retains existing drive mappings when discovery is empty and resets the busy indicator after cleanup errors. | Both Inno variants compiled. Tests simulate service commands, pending recovery and a non-empty drive-hint directory. Upgrade and uninstall still need a disposable Windows installation. |
| 7 | The Vite development proxy rewrites only the expected same-origin loopback requests. The Windows service search restriction is scoped to Windows. | A real Vite proxy and an isolated echo server verified both allowed origins, foreign origins and an unexpected port. A simulated non-Windows environment located FFmpeg. The production origin policy is unchanged. |

## Additional findings

| Area | Implementation and evidence |
|---|---|
| Recovery after extension changes | With explicit inspection, the video at the journal's final path can be adopted when the old path is absent. The final file must be non-empty, inside the library and have the expected stem. Any outstanding backup or stage prevents acknowledgement. The regression test checks rollback and adoption. This action records manual repair and does not verify the movie's quality. |
| Output boundaries and collisions | Separate output checks the destination at publication. Collision handling checks every matching row before moving any stale names aside. Windows uses the scanner's case-insensitive lookup. Other platforms use exact paths. Tests cover multiple stale rows and recovery. |
| Service permissions | The access grant is applied recursively, including to existing files with inheritance disabled. Only the data root loses inheritance. The permissions test uses a disposable file. Verify any actual custom service account separately. See [Windows access-control options](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/icacls). |
| Startup and uninstall | On a sign-in upgrade the [original user](https://jrsoftware.org/ishelp/topic_isxfunc_execasoriginaluser.htm) refreshes an existing startup command without changing the Task Manager approval flag. The test covers missing and disabled entries. When the executable is absent, the fallback waits for the service to stop before deleting its registration. This fallback was compiled and reviewed only. |
| Engine setup | The helper checks package registration for all users and resolves relative tool links from the containing folder. PowerShell parsing and the PATH rejection test ran locally. A real machine-wide install remains untested. |
| Subtitle restart | Unreadable files go to inspection. Separate destinations do not overwrite the source sidecar's size or timestamp. A test leaves one file offline while another recovers. |
| Provider retry | A failed bulk row keeps its provider on individual retry, bypassing both automatic-provider filtering and bulk cleanup. A fake Plex-only provider received the request and the row survived. |
| Library removal | Unresolved journals block deletion even if a subtitle journal has job ID zero. An unreadable journal holds removal until ownership can be established. The test covers a legacy sidecar journal. |
| Media names and preview | The shared formatter avoids missing season and episode values. All 13 routes opened in Edge. Both single-video picker scenarios are described in item 3. |
| H.264 and HDR | Changing a 10-bit profile to H.264 explicitly selects 8-bit H.264 for compatible SDR material. The HDR conflict check still rejects H.264 for HDR sources. An unknown source primary value no longer causes a false failure. Known primaries are still checked. |
| Selected audio | MP4 protection considers selected passthrough tracks. Five tests select or exclude 7.1 TrueHD, DTS, FLAC, MLP and PCM tracks. MKV keeps the lossless fallback. |
| Scanner and migration | Clearing a stale probe failure uses the platform path comparison. Identical completed jobs with a recorded replacement outcome merge once. Unfinished conflicts retain separate jobs for inspection. |

## Limits

The packaged application ran under a temporary loopback address with generated clips. No installation, service change, live account, network outage, real movie or physical GPU matrix was exercised. Keep backups and inspect recovery records before upgrading. The default approval policy still deletes the original unless recovery is enabled.
