<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/readme/hero-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/images/readme/hero-light.svg" />
    <img src="docs/images/readme/hero-dark.svg" width="100%" alt="Media Optimizer by Amazing-Earth: a smaller movie and TV library, with Dolby Vision and HDR10+ kept" />
  </picture>
</p>

<p align="center">
  <a href="https://github.com/Amazing-Earth"><img src="https://img.shields.io/badge/By-Amazing--Earth-F59E0B?style=for-the-badge&labelColor=0b0f19" alt="By Amazing-Earth" /></a>
  <img src="https://img.shields.io/badge/Windows-11-22D3EE?style=for-the-badge&labelColor=0b0f19" alt="Windows 11" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/Licence-GPL--3.0-8B5CF6?style=for-the-badge&labelColor=0b0f19" alt="Licence: GPL-3.0" /></a>
  <img src="https://img.shields.io/badge/Status-0.1.7.15-EC4899?style=for-the-badge&labelColor=0b0f19" alt="Status: 0.1.7.15" />
</p>

**Make your movie and TV library smaller, without losing Dolby Vision, HDR10+ or your originals.**

A free Windows app that shows which videos waste the most space, converts them with your graphics card or processor, and checks every result. Nothing is replaced until you approve it.

<p align="center">
  <a href="https://github.com/Amazing-Earth/media-optimizer/releases"><img src="docs/images/readme/download.svg" width="340" alt="Download for Windows" /></a><br />
  <sub>Windows 11 · check the version on the releases page · <a href="#install">how to install</a></sub>
</p>

![The queue: one movie converting, with the time of each step and live graphs of the computer](docs/images/readme/queue.png)

## Real results

| | Before | After | Smaller by |
|---|---:|---:|---:|
| 4K HDR movie, in about 46 minutes | 55.1 GB | 17.0 GB | **69%** |
| Movie from a DVD | 1.17 GB | 744 MB | **36%** |

Both on an RTX 4090, with the sound and subtitles kept. How much you save depends on the movie: the app shows an estimate before you start.

## How it works

1. **Scan.** Choose your folders. The app reads each video and lists what converting would save.
2. **Convert.** Tick the videos, choose the quality and the format. They are converted one after another.
3. **Check.** The app compares each new file with the original: length, picture size, HDR, sound and subtitles. It also plays the whole file through once to find damage.
4. **Approve.** Play both files, then approve or reject. Rejecting deletes the new file only if it still matches the verified copy. Older jobs without a saved content check can be dismissed with both files kept.

## Your originals are safe

- **You decide.** By default nothing is replaced until you approve it.
- **Approving deletes the original.** That frees the space at once. If you would rather have a way back, switch on the recovery folder in Settings: approved originals then stay there until you delete them.
- **Content checks.** The app compares the staged and installed files with a SHA-256 digest saved at verification.
- **Interrupted replacements.** If a drive is unavailable or the result is uncertain, the app keeps its recovery record. Check History and Events before retrying.
- **It stays on your PC.** The app runs on your computer, only listens there, and uploads no videos.

> [!WARNING]
> This is an early version. Start with a few movies, and compare them on your own TV before you convert a whole library.

## Dolby Vision and HDR10+

Converting with an NVIDIA card normally throws both away. Media Optimizer copies them out of the original, puts them into the new file, and checks that they are there. The Convert screen tells you before you start:

<img src="docs/images/readme/convert.png" width="560" alt="The Convert screen, saying that HDR, Dolby Vision and HDR10+ will be kept" />

With a graphics card this needs H.265, an MKV file and the original picture size. It has been tested with Dolby Vision profile 8.1 and HDR10+ on one whole 4K movie, with an NVIDIA card.

## Features

| | What you get |
|---|---|
| **Formats** | H.265, H.264 and AV1, with eight ready-made quality profiles or your own settings |
| **Speed** | NVIDIA graphics cards for converting and reading, or the processor for the smallest files |
| **Movies** | Filter by minimum estimated savings and sort by percent or space saved. Clear the minimum to include unknown estimates |
| **Batch Convert** | Groups similar videos and skips earlier conversions and files with no expected savings |
| **Subtitles** | Choose which tracks stay, find text subtitles, and fix ones that don't match the speech. Never burned in |
| **Progress** | Time taken and time left for each step, with live graphs of your computer |
| **Libraries** | Folders on this PC, on other drives or on a server, checked for new files if you like |

The Movies minimum starts at 20% and is saved in this browser. “Last run” uses a previous result for the same source and library profile. Other savings are estimates. Changing the conversion settings can change the outcome. The filter only affects this list. Manual approval keeps both files after successful verification, even when the saving is just 1%. Compare them in Review before deciding. A successful technical check cannot guarantee that the picture looks the same.

Media Optimizer checks GitHub once every 24 hours while running, even with the browser closed. When a newer version is available, a banner links to its GitHub release page. Choose **Download on GitHub** and select the Windows setup file under **Assets**. Open **Upgrade** to check now or turn off daily checks. **About** opens links to the author and this repository. On smaller screens, open System Status and look under Application. The app never runs an installer for you.

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/images/readme/queue.png" alt="Conversion Queue" /><p align="center"><b>Conversion Queue</b></p></td>
    <td width="50%"><img src="docs/images/readme/movies.png" alt="Movies" /><p align="center"><b>Movies</b></p></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/images/readme/review.png" alt="Review Required" /><p align="center"><b>Review Required</b></p></td>
    <td width="50%"><img src="docs/images/readme/batch.png" alt="Batch Convert" /><p align="center"><b>Batch Convert</b></p></td>
  </tr>
</table>

<p align="center"><sub>The movies in these pictures are made up.</sub></p>

## Install

1. Download `MediaOptimizer-0.1.7.15-setup.exe` from the [Windows release page](https://github.com/Amazing-Earth/media-optimizer/releases/tag/0.1.7.15). See the [change log](CHANGELOG.md) for safety changes and upgrade advice. Run the setup. It also gets HandBrake, FFmpeg and MKVToolNix for you if they are missing, so stay online. You don't need Node or Python.
2. Windows may warn about an unknown publisher, because the setup is not signed yet. Choose **More info**, then **Run anyway**.
3. Open **Media Optimizer** from the Start menu and choose your folders.

The green **Code** button above gives you the source code, not the app. Other versions are under [Releases](https://github.com/Amazing-Earth/media-optimizer/releases).

You need Windows 11. An NVIDIA graphics card is optional but much faster. More help, also for folders on a server: [docs/INSTALL.md](docs/INSTALL.md).

## What is not ready yet

- Intel and AMD graphics cards are built in but untested.
- Finding subtitles through Plex has been tried on one server. Jellyfin, Radarr, Sonarr and the subtitle sites have not been tried with real accounts, and OpenSubtitles cannot be used yet.
- Picture subtitles cannot be turned into text yet.

The full list is in [docs/KNOWN_ISSUES.md](docs/KNOWN_ISSUES.md), and what comes next in [docs/ROADMAP.md](docs/ROADMAP.md).

## Toolbox

<p align="center">
  <img src="https://img.shields.io/badge/-Python-3776AB?logo=python&style=flat-square&logoColor=white" alt="Python" />
  <img src="https://img.shields.io/badge/-FastAPI-009688?logo=fastapi&style=flat-square&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/-SQLite-003B57?logo=sqlite&style=flat-square&logoColor=white" alt="SQLite" />
  <img src="https://img.shields.io/badge/-React-20232A?logo=react&style=flat-square&logoColor=white" alt="React" />
  <img src="https://img.shields.io/badge/-TypeScript-3178C6?logo=typescript&style=flat-square&logoColor=white" alt="TypeScript" />
  <img src="https://img.shields.io/badge/-Tailwind_CSS-0F172A?logo=tailwindcss&style=flat-square&logoColor=white" alt="Tailwind CSS" />
  <img src="https://img.shields.io/badge/-HandBrake-B5482A?style=flat-square&logoColor=white" alt="HandBrake" />
  <img src="https://img.shields.io/badge/-FFmpeg-007808?logo=ffmpeg&style=flat-square&logoColor=white" alt="FFmpeg" />
  <img src="https://img.shields.io/badge/-Built_with_Claude-D97757?logo=claude&style=flat-square&logoColor=white" alt="Built with Claude" />
  <img src="https://img.shields.io/badge/-Codex-10A37F?style=flat-square&logoColor=white" alt="Codex" />
  <img src="https://img.shields.io/badge/-Qwen-615CED?logo=qwen&style=flat-square&logoColor=white" alt="Qwen" />
  <img src="https://img.shields.io/badge/-Ollama-000000?logo=ollama&style=flat-square&logoColor=white" alt="Ollama" />
</p>

## For developers

Most people should use the installer. To build it from source instead, see [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

Python 3.12, FastAPI and SQLite, with a React and TypeScript interface. You also need Node.js.

```powershell
.\scripts\setup-dev.ps1   # once
.\scripts\dev.ps1         # http://127.0.0.1:7979
```

Please test with generated clips, not your own movies: `python scripts\make_test_media.py <folder>` makes some.

[Development](docs/DEVELOPMENT.md) · [Architecture](docs/ARCHITECTURE.md) · [Decisions](docs/DECISIONS.md) · [Test plan](docs/TEST_PLAN.md) · [Security](docs/SECURITY.md)

## Credits and licence

The hard work is done by [HandBrake](https://handbrake.fr), [FFmpeg](https://ffmpeg.org), [MKVToolNix](https://mkvtoolnix.download), [dovi_tool](https://github.com/quietvoid/dovi_tool), [hdr10plus_tool](https://github.com/quietvoid/hdr10plus_tool) and [ffsubsync](https://github.com/smacke/ffsubsync). Thank you to the people who make them. Their licences are in [docs/THIRD_PARTY_NOTICES.md](docs/THIRD_PARTY_NOTICES.md).

Media Optimizer is made by [Amazing-Earth](https://github.com/Amazing-Earth). Copyright (C) 2026 Amazing-Earth.

It is free software under the [GNU GPL v3.0](LICENSE): you may use, change and share it, and copies and changed versions must keep this notice and stay under the same licence.
