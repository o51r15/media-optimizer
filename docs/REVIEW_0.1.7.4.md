# Local review of Media Optimizer 0.1.7.4

The numbers follow the 19 December 2026 review of 0.1.7.3. The table records the code changes and what to inspect when testing them. The [Windows results](TEST_PLAN.md#windows-0174) distinguish automated checks from tests that still need real equipment or accounts.

## Local access and installation

| Finding | Change | Where to check |
|---|---|---|
| 1 | Validate the local Host and port, compare browser Origin, refuse cross-site writes and block framing. Local automation without browser headers remains supported. | `api/app.py`, `test_audit_regressions.py`, [browser request guidance](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html) |
| 2 | Apply the loopback restriction in the common server factory used by the console, tray and service. | `__main__.py`, `test_running.py` |
| 3 | Use bundled or machine-wide engines under the installed service and elevated app. Resolve Windows utilities by full path. Keep DLLs beside the installed engines. | `engines/__init__.py`, `service.py`, `opener.py`, `setup-engines.ps1`, `test_packaging.py` |
| 4 | Remove the old Users read grant recursively and preserve explicit permissions for other service accounts. Handle usernames with no domain. Inspect inherited and explicit rights on an upgrade. | `service.py`, [Windows access control options](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/icacls) |

The API has no user login. Software running on the same PC still has local access. The permission changes do not replace a review of existing custom grants.

## Originals, recovery and subtitles

| Finding | Change | Where to check |
|---|---|---|
| 5 | Retain forced flags from embedded text and sidecars. Forced translations cannot replace full dialogue in the same language. | `subtracks.py`, `tracks.py`, `test_audit_regressions.py` |
| 6 | Check the library boundary during conversion, publication and journal replay. Check older recovery records against the current library before replay. | `worker.py`, `replace.py`, `test_replacement_safety.py` |
| 7 | Serialize cancellation with queue claims and the start of replacement. A cancellation can no longer succeed after the swap has begun. Preserve a changed copy during cancellation. | `worker.py`, `jobs.py`, `test_stopping.py` |
| 8 | Stage and verify recovery copies before publishing. Retain history for missing destinations. Record approval destinations before publication. Defer drive remapping until elevation and stop if journals need attention. Allow acknowledgement of manual recovery from History. | `replace.py`, `worker.py`, `tray.py`, `service.py`, `Queue.tsx` |
| 9 | Use unique staged subtitles and a publish operation that refuses overwrites. Serialize approval with video replacement and rejection. Hold interrupted work for inspection and reconcile journalled subtitle replacements. | `subtitles.py`, `worker.py`, `test_subtitles.py` |
| 10 | Refuse library removal while scans, conversions, reviews, subtitle work or unresolved replacements depend on it. Check and remove within a transaction. | `api/app.py`, `scanner.py` |

If two installations have unfinished conversions of the same video, migration retains each job, output and journal under separate IDs. Automatic recovery waits for inspection. Save both copies before resolving either job. For an interrupted operation, restore access to the library and read History and Events first. The resolution action never repairs or deletes a file.

## Media pipeline

| Finding | Change | Where to check |
|---|---|---|
| 11 | Select the 10-bit AMD AV1 encoder for 10-bit work. Refuse unavailable encoders and check HDR depth, primaries and transfer when known. | `profiles.py`, `custom_profiles.py`, `engines/verify.py` |
| 12 | Use the first video stream excluding attached pictures for HDR detection, extraction, timestamps and decode checks. | `engines/ffprobe.py`, `engines/dynamic_hdr.py`, [FFmpeg stream specifiers](https://ffmpeg.org/ffmpeg.html#Stream-specifiers) |
| 13 | Recognize HLG with Dolby Vision separately from Dolby Vision with no standard HDR base. Verify the HLG transfer. | `engines/ffprobe.py`, `rules.py`, `engines/verify.py` |
| 14 | Stop when timestamps are missing or alignment is ambiguous. Rebase negative times with submillisecond precision. Keep diagnostics out of machine-readable output. Inspect merge exit codes and locate both MKV tools independently. | `engines/dynamic_hdr.py`, `engines/subsync.py`, `test_dynamic_hdr.py` |
| 15 | Align expected audio channels with the chosen mixdown and distinguish DTS-HD HRA from lossless audio. Check crop bounds, track counts and HDR diagnostics. Handle missing probe values, unusual pixel formats and implausible frame rates. Wait for cancelled tools and retry temporary file locks. Check hardware, Dolby Vision and tools in preview. | `engines/handbrake.py`, `tracks.py`, `rules.py`, `batch.py`, `test_verify.py`, [HandBrake options](https://handbrake.fr/docs/en/latest/cli/command-line-reference.html) |

## Connections, publishing and setup

| Finding | Change | Where to check |
|---|---|---|
| 16 | Send GET for a Plex section refresh and verify the HTTP method in the simulated service. | `providers/mediaserver.py`, `test_mediaservers.py`, [Plex section refresh](https://www.plexopedia.com/plex-media-server/api/library/scan-single/) |
| 17 | Refresh expired tokens, disable inherited proxy settings for provider traffic, bound subtitle reads and reject HTML before caching. Decode legacy text, handle malformed responses and credential errors, synchronize search results and retain chosen bulk release details. | `providers/`, `subfetch.py`, `subbulk.py`, `subtitles.py`, `test_opensubtitles.py`, `test_find_subtitles.py` |
| 18 | Normalize aliases and case, isolate failed arrivals, preserve events during scans, skip empty files and allow shared readers. Reset manual scan controls for later rescans. | `scanner.py`, `watcher.py`, `pathmap.py`, `test_watcher.py` |
| 19 | Validate committed content, private markers, filenames and links before updating the separate publication checkout. Refuse unrelated files and dirty checkouts. The external export utility stays outside this repository. | Compare the sanitized snapshot with the publication tree. Existing published commits and releases require separate decisions. |
| 20 | Preserve startup preferences, check the previous installation folder and service results, avoid forced termination and handle a missing executable at uninstall. Keep full tool installations. Support numeric release tags and disable proxies for tray requests. | `installer.iss`, `setup-engines.ps1`, `tray.py`, installer workflow. The [original-user launch function](https://jrsoftware.org/ishelp/topic_isxfunc_execasoriginaluser.htm) is used only during setup. |

## Additional interface and data findings

- Review freezes the confirmed IDs and the chosen original-file policy. Queue controls disable conflicting actions. Reordering checks the target and aligns priority.
- Manual subtitle choices are reflected in preview. Starting a job requires a separate confirmation for track removal. Failed embedding requests leave the dialog usable. Series selection can reach profile overrides.
- The API rejects invalid intervals, nonpositive limits, blank paths, cross-library work or recovery folders and conflicting roots. Library edits refresh eligibility. Folder mappings are validated before saving. Hardware probes cannot share temporary outputs.
- Subtitle retries use the individual request. Existing external files retain their identity. Unknown episode numbers, missing sizes and loading protection settings have explicit display states.
- Title and season parsing, profile tags, MP4 comments, subtitle extraction, language aliases, pending subtitle counts, built-in profile settings, preset imports and test clip formats were corrected.
