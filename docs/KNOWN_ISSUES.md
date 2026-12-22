# Known issues

## OpenSubtitles downloads
* **Untested against the real site.** Search, sign-in, quota and download handling were written from the official documentation and tested only against a fake site. Off by default.
* **The app has no key of its own yet,** so it cannot be used until one is registered. The site requires one key per application and bans apps that ask each user for one, so people enter only their username and password. How to build the key in: [OPENSUBTITLES.md](OPENSUBTITLES.md).

## Radarr and Sonarr
* **Untested against real servers.** Written from their official API descriptions and tested with a fake server. To try it: Settings, enter the address and API key, then **Test connection**. This only reads the version.
* An import announced while the app is closing can be lost if its library is not watched.

## Plex and Jellyfin
* **Untested against real servers.** Written from their official API descriptions and tested with fake servers. **Test connection** only reads.

## Watching
* The Windows watcher permits concurrent readers. Writers and exclusive locks can still delay processing.

## Windows package
* **Changing to the background service from the icon was not tried with the real service.** The steps, refusing the Windows question, and the data folder's rights are tested; the service itself was last tested by hand on 2026-12-15.
* In *When I sign in* mode nothing is converted while nobody is signed in.
* If several people use the computer, only the one who installed the app can run it in *When I sign in* mode: access to the shared data folder depends on the permissions granted by setup.
* Not signed, so SmartScreen warns.
* The web page has no sign-in. Anyone using this computer can open it and change settings.
* Uninstalling leaves the service account's Windows profile in `C:\Windows\ServiceProfiles\MediaOptimizer`.
* Uninstalling leaves keys in the credential store of the service's account.

## Conversion
* HandBrake drops "forced" flags on audio and on non-default subtitles. The job warns about it.
* For 7.1 audio, prefer MKV. A conversion that would unexpectedly change the channel count fails verification.
* Subtitles whose timing drifts partway through a film are flagged, not fixed.

## Find subtitles

* **Never tried against the real sites.** SubSource follows its [documentation](https://subsource.net/api-docs); all tests use a stand-in. How it spells most language names in requests is an assumption: only English and Spanish are documented.
* **Plex is experimental.** Searching subtitles is not in Plex's published API; the calls are the ones python-plexapi makes. Searching and adding worked on a real server (1.43.5) on 2026-12-17, but Plex answered 404 to the clean-up, so its own copy of that subtitle may still be there. 0.1.1 checks the result; that is untested on a real server.
* SubDL and Podnapisi are not included: on 2026-12-16 their documentation could not be read (SubDL refused access, Podnapisi did not answer).
* Two people searching the same video in the same language share the last answer, so the second search replaces the first list.
* A search list is lost when the app restarts; search again then.
