"""Recognise files this app has already converted, so that they are not converted again.

Three signs, in order of trust:
* the database record of the conversion;
* a tag inside the file, which survives renaming, moving and reinstalling the app;
* the ending of the file name, such as "Film - converted.mkv", or such a copy beside the original.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .db import Database

TAG = "MEDIAOPT_CONVERTED"
DEFAULT_SUFFIX = " - converted"
_OLD_SUFFIX = re.compile(r"(?:[._]| - )optimized(-\d+)?$", re.I)  # before 2026-12-15
_VALUE = re.compile(TAG + r"=(\d{4}-\d{2}-\d{2}); ([^|]+)")


def tag_value(profile_name: str) -> str:
    profile_name = profile_name.replace("%", "%25").replace("|", "%7C")
    return f"{time.strftime('%Y-%m-%d')}; {profile_name}"


def read_tag(tags: dict | None) -> tuple[str, str] | None:
    """(date, profile name) from the tags of a file. MP4 has no free tags, so there it is part of the comment."""
    for key, value in (tags or {}).items():
        text = f"{TAG}={value}" if key.upper() == TAG else str(value) if key.lower() == "comment" else ""
        if m := _VALUE.search(text):
            return m.group(1), m.group(2).strip().replace("%7C", "|").replace("%25", "%")
    return None


def suffix(db: Database) -> str:
    r = db.one("SELECT value FROM settings WHERE key='converted_suffix'")
    return json.loads(r["value"]) if r else DEFAULT_SUFFIX


def suffix_problem(value) -> str | None:
    if not isinstance(value, str) or not 2 <= len(value) <= 40 or not any(c.isalpha() for c in value):
        return "the ending needs 2 to 40 characters, including a letter"
    if re.search(r'[\\/:*?"<>|\x00-\x1f]', value) or value != value.rstrip(" ."):
        return 'the ending cannot contain \\ / : * ? " < > | or finish with a space or a dot'
    return None


def original_stem(name: str, ending: str) -> str | None:
    """"Film" for "Film - converted.mkv" or "Film - converted-2.mkv"; None for other names."""
    stem = Path(name).stem
    for e in (ending, DEFAULT_SUFFIX):
        if m := re.search(re.escape(e) + r"(-\d+)?$", stem, re.I):
            return stem[:m.start()] or None
    m = _OLD_SUFFIX.search(stem)
    return (stem[:m.start()] or None) if m else None


def copy_beside(path: str, names: list[str], ending: str, is_video) -> bool:
    """True if the folder also holds a converted copy of this file."""
    stem = Path(path).stem.lower()
    return any((original_stem(n, ending) or "").lower() == stem for n in names if is_video(n))


def describe(media: dict, ending: str) -> dict | None:
    """When and how a file was converted; None if it was not. Unknown parts are None."""
    if media.get("converted_at") or media.get("converted_with"):
        return {"at": media.get("converted_at"), "with": media.get("converted_with"), "sign": "record"}
    if original_stem(media.get("path") or "", ending):
        return {"at": None, "with": None, "sign": "name"}
    if media.get("converted_copy"):
        return {"at": None, "with": None, "sign": "copy"}
    return None
