"""What a conversion would do: every file judged with the chosen profile, without reading or changing it."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

from . import converted, jobs, profiles, rules, subtitles, tracks
from .db import Database
from .engines import dynamic_hdr, handbrake
from .engines.verify import _lang

_FIELDS = ("id", "title", "year", "series", "season", "episode", "path", "size_bytes", "video_codec", "resolution",
           "hdr", "status", "audio_codecs")


# How the subtitles of media file {0} are stored: text if any are, otherwise picture or styled. NULL without subtitles.
SUBS_KIND = ("(SELECT CASE WHEN SUM(s.codec IN ('subrip','srt','mov_text','webvtt','text')) > 0 THEN 'text' "
             "WHEN SUM(s.codec NOT IN ('ass','ssa')) > 0 THEN 'picture' WHEN COUNT(*) > 0 THEN 'styled' END "
             "FROM subtitles s WHERE s.media_id={0} "
             "AND (s.kind='embedded' OR s.size_bytes IS NOT NULL OR s.origin IS NULL))")


def plan(db: Database, profile_key: str | None = None, library_id: int | None = None) -> dict:
    """``profile_key`` None: each library's own profile.

    ``left_out`` counts the other files: converted, working (in the queue or waiting for approval), tried (an earlier
    result with this profile was turned down) and the kinds of ``rules.Decision``.
    """
    libs = {x["id"]: x for x in db.query("SELECT * FROM libraries")
            if library_id is None or x["id"] == library_id}
    chosen = {i: profiles.get(profile_key or x["profile"], db) for i, x in libs.items()}
    ending = converted.suffix(db)
    turned_down = {(r["media_id"], r["profile"], r["source_size"], r["source_mtime_ns"]) for r in db.query(
        "SELECT media_id, profile, source_size, source_mtime_ns FROM jobs WHERE status='rejected'")}
    items, left = [], Counter()
    for m in db.query("SELECT * FROM media_files WHERE missing=0 ORDER BY size_bytes DESC"):
        lib = libs.get(m["library_id"])
        if not lib:
            continue
        prof = chosen[lib["id"]]
        if m["status"] in jobs.ACTIVE:
            left["working"] += 1
        elif converted.describe(m, ending):
            left["converted"] += 1
        elif (m["id"], prof["key"], m["size_bytes"], m["mtime_ns"]) in turned_down \
                or (m["status"] == "completed" and lib["protection_mode"] == "dry_run"):
            left["tried"] += 1
        else:
            d = rules.evaluate(m, lib, prof, ending)
            if d.eligible:
                items.append({**{k: m[k] for k in _FIELDS}, "est_size_bytes": d.est_size_bytes,
                              "library": lib["name"]})
            else:
                left[d.kind] += 1
    return {"items": items, "left_out": dict(left),
            "needs_approval": any(x["protection_mode"] == "manual_approval" for x in libs.values())}


def explain(db: Database, rows: list[dict]) -> None:
    """Add ``reason`` to listed videos that are left out: its kind, and details where there are any."""
    ending, libs = converted.suffix(db), {}
    for r in rows:
        r["reason"] = None
        if r["status"] not in ("skipped", "needs_review"):
            continue
        m = db.one("SELECT * FROM media_files WHERE id=?", (r["id"],))
        if m["library_id"] not in libs:
            lib = db.one("SELECT * FROM libraries WHERE id=?", (m["library_id"],))
            libs[lib["id"]] = lib, profiles.get(lib["profile"], db)
        d = rules.evaluate(m, *libs[m["library_id"]], ending)
        # The rules would convert it, so it was left out because its result was turned down.
        kind = "rejected" if d.eligible else d.kind
        r["reason"] = {"kind": kind, "text": f"{d.reason[0].upper()}{d.reason[1:]}."
                       if kind in ("unreadable", "profile", "small_gain") else None}


def past_speeds(db: Database) -> dict[tuple[str, str, str], float]:
    """Frames per second of earlier conversions here, by encoder, its preset and picture size."""
    seen = defaultdict(list)
    for r in db.query("SELECT j.command, j.fps, m.resolution FROM jobs j JOIN media_files m ON m.id=j.media_id "
                      "WHERE j.fps > 0 AND j.progress >= 100 AND j.command IS NOT NULL AND m.duration_s >= 60 "
                      "ORDER BY j.id DESC LIMIT 200"):
        cmd = json.loads(r["command"])
        if "-e" in cmd and "--encoder-preset" in cmd:
            seen[cmd[cmd.index("-e") + 1], cmd[cmd.index("--encoder-preset") + 1], r["resolution"]].append(r["fps"])
    return {k: sum(v) / len(v) for k, v in seen.items()}


def _count_tracks(info: dict, m: dict, found: list, kept: list[int], choice: dict, library: str, prof: dict) -> None:
    if not found or not prof.get("keep_subtitles", True):
        return
    mine, _ = tracks.decide_subtitles(prof, found, {"mode": "languages", "languages": info["languages"]})
    known = {_lang(s.language) for s in found} - {"und"}
    info["mine"], info["kept"] = mine, kept  # for the list of tracks, which is only shown for a single video
    info["many"] += len(found) > info["limit"]
    info["other"] += any(not tracks.in_languages(x, info["languages"]) for x in known)
    info["nothing_mine"] += not any(tracks.in_languages(s.language, info["languages"]) for s in found)
    info["auto"] += tracks.subtitle_choice({"mode": "auto"}, library, [], len(found))["mode"] != library
    info["removed"] += len(found) - len(kept) if choice["mode"] != "choose" else 0
    if not info["most"] or len(found) > info["most"]["tracks"]:
        info["most"] = {**{k: m[k] for k in ("title", "series", "season", "episode", "path")},
                        "tracks": len(found), "languages": len(known)}


def _has_dynamic(info: dict, m: dict, single: bool, ffprobe_path: str | None) -> bool:
    """Whether a video has Dolby Vision or HDR10+. Only a single video is looked at: the scan does not notice HDR10+.
    ``checked``: it was, so nothing found means there is none."""
    has = (m["hdr"] or "").startswith("DV")
    if single and m["hdr"]:
        try:
            found = dynamic_hdr.read(m["path"], ffprobe_path)
            has, info["name"], info["checked"] = bool(found), str(found) or None, True
        except dynamic_hdr.DynamicHdrError:
            pass
    return has


def _count_dynamic(info: dict, has: bool, m: dict, prof: dict, encoder: str) -> None:
    """What becomes of Dolby Vision and HDR10+."""
    if has:
        why = dynamic_hdr.lost_because(prof, encoder, m["video_codec"], m["width"], m["height"])
        if why:
            info["lost"][why] += 1
        else:
            info["kept"] += 1


def preview(db: Database, ids: list[int], profile_key: str | None, codec: str | None, hardware: str | None,
            verified_hw: list[str], encoders: list[str], online: bool = False,
            subtitle_tracks: dict | None = None, custom: dict | None = None,
            ffprobe_path: str | None = None) -> dict:
    """What "Start" would do with these files, for the page that asks first.

    ``ids`` can be converted, ``little_ids`` are estimated to save no space and need an opt-in, and
    ``blocked`` counts files that cannot be converted this way, by reason. ``seconds`` is a rough time for ``ids``,
    one after another, or None when similar videos have not been converted here yet.
    ``subtitles`` counts the videos by how their subtitles are stored. ``online``: a subtitle site is set up.
    ``custom``: settings made for this conversion, instead of a profile. ``hdr`` and ``uhd_hdr`` count all files,
    also those left out, because the choices depend on them. ``tracks``: the subtitle tracks of the files that can be
    converted: how many have "many" or some in "other" languages, the one with the "most", and what this would remove.
    """
    ending = converted.suffix(db)
    good, little, blocked = [], [], Counter()
    sizes = {True: [0, 0], False: [0, 0]}  # worth it -> [now, estimate]
    subs = {True: Counter(), False: Counter()}
    ids = list(dict.fromkeys(ids))
    seconds, speeds = 0.0, past_speeds(db)
    dynamic = {"kept": 0, "lost": Counter(), "name": None, "checked": False}
    total = hdr = uhd_hdr = 0
    libs: dict[int, dict] = {}
    mine = subtitles.my_languages(db)
    track_info = {"languages": mine, "limit": tracks.MANY_SUBTITLES, "many": 0, "other": 0, "auto": 0, "removed": 0,
                  "nothing_mine": 0, "most": None, "mine": [], "kept": []}
    for mid in ids:
        m = db.one(f"SELECT m.*, {SUBS_KIND.format('m.id')} AS subs_kind FROM media_files m "
                   "WHERE m.id=? AND m.missing=0", (mid,))
        if not m:
            blocked["no longer there"] += 1
            continue
        if m["library_id"] not in libs:
            lib = db.one("SELECT * FROM libraries WHERE id=?", (m["library_id"],))
            key = profile_key or lib["profile"]
            prof = custom or profiles.get(f"{key.partition('@')[0]}@{codec}" if codec else key, db)
            enc, kind = profiles.choose_encoder(prof, hardware or lib["hardware"], verified_hw, encoders)
            libs[lib["id"]] = {"lib": lib, "profile": prof, "example": None, "encoder": enc, "uses": kind}
        lib, prof = libs[m["library_id"]]["lib"], libs[m["library_id"]]["profile"]
        total += 1
        hdr += bool(m["hdr"])
        uhd_hdr += bool(m["hdr"]) and (m["width"] or 0) > 1920
        has_dynamic = _has_dynamic(dynamic, m, len(ids) == 1, ffprobe_path)  # also if it cannot be converted this way
        reason = None
        if m["status"] in jobs.ACTIVE:
            reason = "already in the queue or waiting for approval"
        elif not prof.get("convert", True):
            reason = "the profile of the library does not convert"
        elif m["probe_error"]:
            reason = "could not be read"
        else:
            found = rules._tracks(m)[1]
            choice = tracks.subtitle_choice(subtitle_tracks, lib["subtitle_tracks"], mine, len(found))
            # Preview the exact selection. Starting the job still requires separate confirmation.
            if choice["mode"] == "choose":
                choice = {**choice, "confirmed": True}
            kept, _ = tracks.decide_subtitles(prof, found, choice)
            reason = tracks.conflict({**prof, "subtitle_indexes": kept}, m["hdr"], found)
            if reason and len(ids) == 1:
                _count_tracks(track_info, m, found, kept, choice, lib["subtitle_tracks"], prof)
        if not reason and m["hdr"] == "DV":
            reason = "Dolby Vision without a standard HDR base cannot be converted safely"
        selected = libs[lib["id"]]["encoder"]
        if not reason and encoders and selected not in encoders:
            reason = f"this HandBrake installation lacks {selected}"
        if not reason and has_dynamic:
            if handbrake.is_hardware(selected) and not dynamic_hdr.lost_because(
                    prof, selected, m["video_codec"], m["width"], m["height"]):
                if missing := dynamic_hdr.missing_tools():
                    reason = "missing HDR tools: " + ", ".join(missing)
        if reason:
            blocked[reason] += 1
            continue
        _count_tracks(track_info, m, found, kept, choice, lib["subtitle_tracks"], prof)
        est = rules.estimate_size(m, prof)
        worth = est is None or est < m["size_bytes"]
        (good if worth else little).append(mid)
        subs[worth][m["subs_kind"] or "none"] += 1
        sizes[worth][0] += m["size_bytes"]
        sizes[worth][1] += m["size_bytes"] if est is None else est
        if worth and seconds is not None:
            enc = libs[lib["id"]]["encoder"]
            speed = speeds.get((enc, handbrake._preset_for(enc, prof.get("encoder_preset", "medium")), m["resolution"]))
            seconds = seconds + (m["duration_s"] or 0) * (m["fps"] or 24) / speed if speed else None
        _count_dynamic(dynamic, has_dynamic, m, prof, libs[lib["id"]]["encoder"])
        if worth or not libs[lib["id"]]["example"]:
            src = Path(m["path"])
            ext = ".mp4" if prof.get("container") == "av_mp4" else ".mkv"
            libs[lib["id"]]["example"] = libs[lib["id"]]["example"] or {
                "original": str(src), "converted": str(src.with_name(f"{src.stem}{ending}{ext}"))}

    def settings(x: dict) -> dict:
        p = x["profile"]
        card = profiles.choose_encoder({**p, "encoder": "auto"}, "gpu", verified_hw, encoders)[1] == "gpu"
        return {"codec": p.get("codec"), "uses": x["uses"], "encoder": x["encoder"], "card_works": card,
                "adds_subtitles": p.get("container") != "av_mp4" and p.get("keep_subtitles", True),
                "hardware": hardware or x["lib"]["hardware"], "max_height": p.get("max_height"),
                "max_width": p.get("max_width"), "scale": profiles.quality_scale(x["encoder"]),
                "quality": p.get("hw_quality" if x["uses"] == "gpu" else "quality")}
    return {
        "single_id": ids[0] if len(ids) == 1 else None,
        "ids": good, "little_ids": little, "blocked": [{"reason": r, "count": n} for r, n in blocked.items()],
        "size_bytes": sizes[True][0], "est_size_bytes": sizes[True][1],
        "little_size_bytes": sizes[False][0], "little_est_size_bytes": sizes[False][1],
        "dynamic_hdr": {**dynamic, "lost": [{"reason": r, "count": n} for r, n in dynamic["lost"].items()]},
        "total": total, "hdr": hdr, "uhd_hdr": uhd_hdr,
        "subtitles": dict(subs[True]), "little_subtitles": dict(subs[False]), "opensubtitles": online,
        "tracks": track_info, "seconds": round(seconds) if good and seconds else None,
        "libraries": [{"name": x["lib"]["name"], "protection_mode": x["lib"]["protection_mode"],
                       "subtitle_tracks": x["lib"]["subtitle_tracks"],
                       "profile": x["profile"]["key"].partition("@")[0], "profile_name": x["profile"]["name"],
                       "description": x["profile"].get("description", ""), "example": x["example"],
                       **settings(x)}
                      for x in libs.values()],
    }
