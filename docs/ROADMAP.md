# Roadmap

## Done in 0.1.0-dev
Library scanning with cache · FFprobe analysis incl. HDR/DV · rules + estimates · persistent queue · HandBrakeCLI conversion with live progress · FFprobe/FFmpeg verification · 5 protection modes · journaled crash-safe replacement · Arr-style web UI (Dashboard, Movies, TV, Libraries, Queue, Review, History, Profiles, Status, Events) · dark/light theme · tests · subtitle sync against the audio (ffsubsync) with review · synced subtitle tracks added during conversion · missing subtitles from OpenSubtitles (untested against the real site) · folder watching with automatic queueing · Radarr, Sonarr, Plex and Jellyfin connections (untested against real servers) · processing settings.

## Next (Part A, in order)
1. Convert image subtitles (PGS/VobSub) to SRT with OCR, so Plex does not re-encode the video to show them. This is the next subtitle feature: until then, the check on the Convert screen can only find a text version, not make one.
2. ~~Custom profiles and HandBrake GUI preset import~~ (done 2026-12-15).
3. HandBrakeCLI/FFmpeg download from official sources with checksum verification.
4. Upgrade checks GitHub releases daily and on demand and links to the GitHub release page as of 0.1.7.8. Installer signing and automatic installation remain future work. See INSTALL.md.
5. Authentication for remote access.
6. Storage targets (auto-queue until free space goal), "GB saved per hour" sorting.
7. SSIM/VMAF sample comparison.

## Backlog
* OpenSubtitles: untested against the real API. The app needs a key of its own first: see [OPENSUBTITLES.md](OPENSUBTITLES.md). The feature stays off by default.

## Later
Distributed workers · macOS.

## Dolby Vision and HDR10+: what is left

Profile 8.1 with HDR10+ is kept (see ARCHITECTURE.md). Not tested: profile 7 from discs, which becomes 8.1, profile 8.4, and graphics cards other than NVIDIA. Possible later: AV1 and smaller pictures with a graphics card, and noticing HDR10+ during the scan.
