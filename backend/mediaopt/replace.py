"""Recoverable file replacement with a persistent journal (spec §12).

Never assumes cross-drive or network moves are atomic. The sequence is:

1. ``staged``   copy the verified output next to the original under a hidden
                name, hashing while copying, then re-read the copy and compare.
                An output that already waits in that folder is only renamed.
                Windows can reuse a verified digest while a read handle excludes
                writes, with a fresh identity check at each rename.
2. ``checked``  confirm the original has not changed since the job started.
3. ``swapped``  rename original -> hidden backup name (same folder, so this is a
                rename, not a copy), then rename staged -> final name.
4. ``finalised`` depending on the protection mode, move the backup to the
                recovery folder (verified copy) or delete it. It is deleted only
                after the final file matches the digest recorded at verification.

Each step is written to a JSON journal *before* it runs. On startup,
``recover_all`` rolls any unfinished journal back (before the swap) or
forward (after the swap), or leaves ambiguous cases journalled for another attempt.

Hardlinks: we always create a new file and rename over the path; the old inode
(and any other hardlink, such as a seeding torrent) is left untouched.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from . import paths
from .converted import DEFAULT_SUFFIX

CHUNK = 8 * 1024 * 1024


class ReplaceError(RuntimeError):
    pass


class SourceChanged(ReplaceError):
    pass


@dataclass
class Journal:
    id: str
    job_id: int
    original: str
    output: str
    staged: str
    backup: str
    final: str
    mode: str  # auto_recovery | auto_replace | manual_approval (approved)
    recovery_dir: str | None
    source_size: int
    source_mtime_ns: int
    step: str = "started"
    started: float = 0.0
    output_size: int | None = None  # None: written by an older version
    digest: str | None = None
    kept: str | None = None
    linked: bool = False
    library_root: str | None = None
    subtitle_id: int | None = None


Commit = Callable[[Journal, dict], None]


def _present(path: str) -> bool:
    try:
        os.stat(path)
    except FileNotFoundError:
        os.stat(Path(path).parent)  # fail closed if the directory itself has disappeared
        return False
    return True


def _beside(j: Journal) -> bool:
    return os.path.normcase(os.path.dirname(j.output)) == os.path.normcase(os.path.dirname(j.staged))


def _source_matches(st: os.stat_result, j: Journal) -> bool:
    return st.st_size == j.source_size and st.st_mtime_ns == j.source_mtime_ns


def _check_final(j: Journal, meter: _Meter | None = None, *, report: ReadProgress | None = None) -> None:
    if j.output_size not in (None, os.path.getsize(j.final)):
        raise ReplaceError(f"the new file is not complete at {j.final}")
    if meter:
        meter.begin("Checking the replacement", 1)
    if j.digest and sha256_file(j.final, meter, report=report) != j.digest:
        raise ReplaceError(f"the new file failed its final content check at {j.final}")


# Told how far it is: the part done (0-1), the seconds left if known, and a short line of text.
Progress = Callable[[float, int | None, str], None]


class _Meter:
    """Measure two passes over a file, each worth half the progress bar."""

    def __init__(self, size: int, progress: Progress | None, what: str = "the new file into place",
                 *, checking: bool = False):
        self.size, self.progress = size, progress
        self.begin("Checking the converted file" if checking else f"Copying {what}", 0)

    def begin(self, label: str, half: int) -> None:
        self.label, self.half, self.done, self.start = label, half, 0, time.monotonic()
        self.add(0)

    def add(self, count: int) -> None:
        self.done += count
        if not self.progress or not self.size:
            return
        seconds = time.monotonic() - self.start
        speed = self.done / seconds if seconds > 1 else 0
        to_go = self.size * (2 - self.half) - self.done
        text = f"{self.label}: {self.done / 2**30:.1f} of {self.size / 2**30:.1f} GB"
        self.progress(min(1.0, (self.half + self.done / self.size) / 2), round(to_go / speed) if speed else None,
                      text + (f", {speed / 1e6:.0f} MB/s" if speed else ""))


def _sha256_copy(src: str, dst: str, meter: _Meter) -> str:
    h = hashlib.sha256()
    with open(src, "rb") as fi, open(dst, "xb") as fo:
        while True:
            b = fi.read(CHUNK)
            if not b:
                break
            h.update(b)
            fo.write(b)
            meter.add(len(b))
        fo.flush()
        os.fsync(fo.fileno())
    return h.hexdigest()


ReadProgress = Callable[[int, int], None]


def sha256_file(path: str, meter: _Meter | None = None, *, report: ReadProgress | None = None) -> str:
    with open(path, "rb") as f:
        return _hash_stream(f, meter, report)


def _hash_stream(f, meter: _Meter | None, report: ReadProgress | None = None) -> str:
    h = hashlib.sha256()
    if report:
        total = os.fstat(f.fileno()).st_size
        done, last = 0, time.monotonic()
        report(0, total)
    while True:
        b = f.read(CHUNK)
        if not b:
            break
        h.update(b)
        if meter:
            meter.add(len(b))
        if report:
            done += len(b)
            now = time.monotonic()
            if now - last >= 0.5:
                report(done, total)
                last = now
    if report:
        report(done, total)
    return h.hexdigest()


def _protected_open(path: str, *, final: bool = False, delete: bool = False):
    """Deny writers, allow playback. Only the waiting handle allows renames."""
    import msvcrt

    import pywintypes
    import win32con
    import win32file

    access = win32file.GENERIC_READ | (win32con.DELETE if delete else 0)
    share = win32file.FILE_SHARE_READ | (0 if final or delete else win32file.FILE_SHARE_DELETE)
    try:
        handle = win32file.CreateFile(path, access, share, None, win32file.OPEN_EXISTING,
                                      0x00200000, None)  # FILE_FLAG_OPEN_REPARSE_POINT
    except pywintypes.error as exc:
        raise OSError(str(exc)) from exc
    fd = msvcrt.open_osfhandle(int(handle), os.O_RDONLY | os.O_BINARY)
    handle.Detach()  # the descriptor now owns the handle
    return os.fdopen(fd, "rb")


class ReviewGuard:
    """Reuse the destination digest only while Windows has continuously excluded writers."""

    def __init__(self):
        self.file = None
        self.identity = None
        self.digest = None

    def close(self) -> None:
        if self.file is not None:
            with contextlib.suppress(OSError):
                self.file.close()
        self.file = self.identity = self.digest = None

    @staticmethod
    def _identity(stream):
        st = os.fstat(stream.fileno())
        if (not st.st_dev or not st.st_ino or st.st_nlink != 1
                or getattr(st, "st_file_attributes", 0) & 0x400):  # reparse point
            raise OSError("no unambiguous file identity")
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns

    def read(self, path: str, meter: _Meter | None) -> str:
        self.close()
        if os.name == "nt":
            try:
                self.file = _protected_open(path)
                self.identity = self._identity(self.file)
            except (OSError, ImportError):
                self.close()
        if self.file is None:
            return sha256_file(path, meter)
        try:
            self.digest = _hash_stream(self.file, meter)
            if self.identity != self._identity(self.file):
                raise ReplaceError("the saved file changed while it was being checked")
            return self.digest
        except BaseException:
            self.close()
            raise

    def confirm(self, path: str, digest: str, *, final: bool = False, delete: bool = False) -> bool:
        """Compare open files, never trust the path, timestamp or saved database row alone."""
        if self.file is None or not digest or digest != self.digest:
            return False
        try:
            with _protected_open(path, final=final, delete=delete) as current:
                if self.identity != self._identity(self.file) or self.identity != self._identity(current):
                    return False
                if delete:
                    # Delete this exact file, even if a different one later takes its name.
                    import msvcrt

                    import pywintypes
                    import win32file
                    try:
                        win32file.SetFileInformationByHandle(msvcrt.get_osfhandle(current.fileno()),
                                                             win32file.FileDispositionInfo, True)
                    except pywintypes.error:
                        return False
                elif final:
                    # Keep the final name protected until the backup has been handled.
                    self.file.close()
                    self.file = os.fdopen(os.dup(current.fileno()), "rb")
                return True
        except (OSError, ValueError):
            return False


def verified_copy(src: str, dst: str, progress: Progress | None = None, what: str = "the new file into place",
                  guard: ReviewGuard | None = None) -> str:
    """Copy and prove the destination is byte-identical."""
    meter = _Meter(os.path.getsize(src), progress, what)
    digest = _sha256_copy(src, dst, meter)
    meter.begin("Checking the copy", 1)
    actual = guard.read(dst, meter) if guard else sha256_file(dst, meter)
    if os.path.getsize(dst) != os.path.getsize(src) or actual != digest:
        try:
            os.remove(dst)
        finally:
            raise ReplaceError(f"verification of copied file failed: {dst}")
    return digest


def publish(src: str, dst: str) -> None:
    """Publish a complete file without overwriting a concurrent arrival."""
    if os.name == "nt":
        os.rename(src, dst)
    else:
        os.link(src, dst)
        os.unlink(src)


def _guard(j: Journal) -> None:
    if not j.library_root:
        return
    for path in (j.original, j.final, j.backup, j.staged):
        if not paths.is_within(path, j.library_root):
            raise ReplaceError(f"replacement path outside the library: {path}")
    if _beside(j) and not paths.is_within(j.output, j.library_root):
        raise ReplaceError("waiting file outside the library")


def verified_move(src: str, dst: str, progress: Progress | None = None, what: str = "the file") -> None:
    """Move across volumes safely: rename if possible, else verified copy then delete."""
    if os.path.exists(dst):
        raise FileExistsError(dst)
    try:
        publish(src, dst)  # same volume
        return
    except OSError:
        pass  # different volume or share: fall back to verified copy
    partial = f"{dst}.{uuid.uuid4().hex}.partial"
    try:
        verified_copy(src, partial, progress, what)
        publish(partial, dst)
    finally:
        with contextlib.suppress(OSError):
            os.remove(partial)
    os.remove(src)


class Replacer:
    def __init__(self, journal_dir: Path):
        self.journal_dir = Path(journal_dir)
        self.journal_dir.mkdir(parents=True, exist_ok=True)

    def _write(self, j: Journal) -> None:
        p = self.journal_dir / f"{j.id}.json"
        tmp = p.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as stream:
            json.dump(asdict(j), stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, p)

    def _step(self, j: Journal, step: str) -> None:
        j.step = step
        self._write(j)

    def _done(self, j: Journal) -> None:
        (self.journal_dir / f"{j.id}.json").unlink(missing_ok=True)

    @staticmethod
    def hidden(path: str, tag: str) -> str:
        p = Path(path)
        return str(p.with_name(f".{p.name}.mediaopt-{tag}"))

    def replace(self, job_id: int, original: str, output: str, mode: str,
                source_size: int, source_mtime_ns: int, recovery_dir: str | None = None,
                library_root: str | None = None, progress: Progress | None = None,
                expected_digest: str | None = None, on_commit: Commit | None = None,
                subtitle_id: int | None = None, guard: ReviewGuard | None = None) -> dict:
        if mode not in ("auto_recovery", "auto_replace", "manual_approval"):
            raise ReplaceError(f"mode {mode} does not replace originals")
        if library_root:
            paths.ensure_within(original, library_root)
        orig = Path(original)
        final = str(orig.with_suffix(Path(output).suffix))
        if os.path.normcase(final) == os.path.normcase(original):
            final = original
        if os.path.normcase(output) in (os.path.normcase(original), os.path.normcase(final)):
            raise ReplaceError("the converted file must have its own path")
        if final != original and _present(final):
            raise ReplaceError(f"a different file already exists at {final}")
        # Never reuse a backup left by this or an older version, even after a lost journal.
        for name in os.listdir(orig.parent):
            if name.casefold().startswith(f".{orig.name}.".casefold()) and name.endswith("mediaopt-original"):
                raise ReplaceError(f"check the existing original backup before retrying: {orig.parent / name}")
        if not recovery_dir and library_root:
            rel = Path(os.path.relpath(orig, library_root))
            recovery_dir = str(Path(library_root) / ".mediaopt-recovery" / rel.parent)
        token = uuid.uuid4().hex
        j = Journal(
            subtitle_id=subtitle_id,
            id=token, job_id=job_id, original=original, output=output, library_root=library_root,
            staged=self.hidden(f"{final}.{token}", "staged"), backup=self.hidden(f"{original}.{token}", "original"),
            final=final, mode=mode, recovery_dir=recovery_dir,
            source_size=source_size, source_mtime_ns=source_mtime_ns, started=time.time(),
            output_size=os.path.getsize(output), digest=expected_digest or sha256_file(output),
        )
        _guard(j)
        self._write(j)
        try:
            meter = None
            if _beside(j):
                try:
                    os.rename(output, j.staged)
                except PermissionError:
                    if not guard or guard.file is None:
                        raise
                    guard.close()  # some shares cannot rename an open file
                    guard = None
                    os.rename(output, j.staged)
                if guard and guard.confirm(j.staged, j.digest):
                    staged_digest = j.digest
                else:
                    if progress:
                        meter = _Meter(j.output_size, progress, checking=True)
                    staged_digest = guard.read(j.staged, meter) if guard else sha256_file(j.staged, meter)
            else:
                staged_digest = verified_copy(output, j.staged, progress)
            if staged_digest != j.digest:
                raise ReplaceError(f"the converted file changed after it was checked: {output}")
            self._step(j, "staged")
            st = os.stat(original)
            if not _source_matches(st, j):
                raise SourceChanged("original changed during processing; replacement cancelled")
            j.linked = st.st_nlink > 1
            self._step(j, "swapping")
            _guard(j)
            os.replace(original, j.backup)
            if _present(final):
                raise ReplaceError(f"a different file appeared at {final}")
            try:
                os.replace(j.staged, final)
            except PermissionError:
                if not guard or guard.file is None:
                    raise
                guard.close()
                os.replace(j.staged, final)  # require the full final check after releasing protection
            if not guard or not guard.confirm(j.final, j.digest, final=True):
                _check_final(j, meter)
            self._step(j, "swapped")
        except BaseException:
            if guard:
                guard.close()
            self._rollback(j)
            raise
        return self._finalise(j, progress, on_commit)

    def _finalise(self, j: Journal, progress: Progress | None, on_commit: Commit | None) -> dict:
        # On replay _check_final has just re-read the file. A legacy journal
        # lacks a trusted digest, so always retain its original.
        _guard(j)
        result = {"final": j.final, "recovery_copy": j.kept}
        if _present(j.backup):
            st = os.stat(j.backup)
            if not _source_matches(st, j):
                raise ReplaceError(f"the backup changed; inspect {j.backup}")
            j.linked = j.linked or st.st_nlink > 1
            if j.mode == "auto_replace" and j.digest:
                self._step(j, "deleting")
                if not _delete(j.backup):
                    result["not_deleted"] = j.backup
                    if on_commit:
                        on_commit(j, result)
                    return result
            else:
                rdir = Path(j.recovery_dir or Path(j.original).parent / ".mediaopt-recovery")
                rdir.mkdir(parents=True, exist_ok=True)
                if not j.kept:
                    j.kept = str(rdir / f"{time.strftime('%Y%m%d-%H%M%S')}-{j.id[:8]}-{Path(j.original).name}")
                    self._step(j, "keeping")
                if _present(j.kept):
                    if sha256_file(j.kept) != sha256_file(j.backup):
                        raise ReplaceError(f"check the incomplete recovery copy at {j.kept}")
                    os.remove(j.backup)
                else:
                    verified_move(j.backup, j.kept, progress, "the original to the recovery folder")
                result["recovery_copy"] = j.kept
        elif j.kept:
            if os.stat(j.kept).st_size != j.source_size:
                raise ReplaceError(f"check the recovery copy at {j.kept}")
        elif j.step not in ("deleting", "finalised"):
            raise ReplaceError(f"original backup not found at {j.backup}")
        self._step(j, "finalised")
        if on_commit:
            on_commit(j, result)
        # Never remove a new file which has appeared under a former review name.
        if not _beside(j) and j.digest:
            with contextlib.suppress(OSError):
                if sha256_file(j.output) == j.digest:
                    os.remove(j.output)
        self._done(j)
        return result

    def _rollback(self, j: Journal) -> None:
        _guard(j)
        # Check the directory independently. A missing share can make *all*
        # individual path lookups report "file not found".
        os.stat(Path(j.original).parent)
        if _present(j.backup):
            if not _source_matches(os.stat(j.backup), j):
                raise ReplaceError(f"check the backup at {j.backup}")
            if _present(j.final):
                if _present(j.staged) or (j.final != j.original and _present(j.original)):
                    raise ReplaceError(f"conflicting files at {j.final} and {j.backup}")
                # Also works when original and final are the very same MKV path.
                os.rename(j.final, j.staged)
            if _present(j.original):
                raise ReplaceError(f"cannot restore over another file at {j.original}")
            os.rename(j.backup, j.original)
        st = os.stat(j.original)
        if j.step in ("swapping", "swapped") and not _source_matches(st, j):
            raise ReplaceError(f"cannot confirm the original at {j.original}")
        if _present(j.staged):
            if _beside(j) and not _present(j.output):
                os.rename(j.staged, j.output)
            elif not _beside(j) and _present(j.output):
                os.remove(j.staged)
            else:
                raise ReplaceError(f"check the staged file at {j.staged}")
        self._done(j)

    def has_library_journal(self, root: str, subtitle_ids: set[int]) -> bool:
        """Protect interrupted saves even when the subtitle row is already marked for inspection."""
        for p in self.journal_dir.glob("*.json"):
            try:
                item = json.loads(p.read_text(encoding="utf-8"))
                if (item.get("subtitle_id") in subtitle_ids or item.get("library_root") == root
                        or paths.is_within(item["original"], root)):
                    return True
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                return True  # Ownership is unknown until the unreadable journal is inspected.
        return False

    def pending(self, job_id: int) -> Journal | None:
        for p in self.journal_dir.glob("*.json"):
            with contextlib.suppress(OSError, ValueError, TypeError):
                journal = Journal(**json.loads(p.read_text(encoding="utf-8")))
                if journal.job_id == job_id:
                    return journal
        return None

    def recover_all(self, on_commit: Commit | None = None,
                    before_recover: Callable[[Journal], None] | None = None,
                    progress: Callable[[int], ReadProgress | None] | None = None) -> list[dict]:
        """One unavailable drive must not stop recovery of unrelated jobs."""
        actions = []
        for p in sorted(self.journal_dir.glob("*.json")):
            try:
                j = Journal(**json.loads(p.read_text(encoding="utf-8")))
                if j.id != p.stem:
                    raise ValueError("journal id mismatch")
            except (OSError, ValueError, TypeError):
                actions.append({"journal": p.name, "action": "unreadable journal left in place"})
                continue
            try:
                if before_recover:
                    before_recover(j)
                report = progress(j.job_id) if progress else None
                _guard(j)
                os.stat(Path(j.original).parent)
                forward = j.step in ("swapped", "deleting", "keeping", "finalised")
                if j.step == "swapping" and not _present(j.staged):
                    forward = _present(j.backup) and _present(j.final)
                if forward and j.step == "swapped" and not _present(j.final) and _present(j.backup):
                    forward = False
                if forward:
                    _check_final(j, report=report)
                    left = self._finalise(j, None, on_commit).get("not_deleted")
                    actions.append({"action": f"the old original cannot be deleted yet: {left}"} if left else
                                   {"job_id": j.job_id, "action": "rolled forward"})
                else:
                    self._rollback(j)
                    actions.append({"job_id": j.job_id, "action": "rolled back"})
            except (OSError, ReplaceError) as e:
                actions.append({"job_id": j.job_id, "action": "recovery deferred",
                                "detail": f"{e}. Keep journal {p.name} and check {j.backup}"})
        return actions


def _delete(path: str, tries: int = 4) -> bool:
    """Delete a file that may be read-only, or still open in a player or on a server."""
    for n in range(tries):
        try:
            os.remove(path)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            with contextlib.suppress(OSError):
                os.chmod(path, 0o666)
            if n + 1 < tries:
                time.sleep(0.5 * n)
    return False


def place_separate_output(original: str, output: str, ending: str = DEFAULT_SUFFIX,
                          progress: Progress | None = None, before_publish: Callable[[str], None] | None = None,
                          guard: ReviewGuard | None = None) -> str:
    """Separate-output mode: keep both files; the new one gets an ending such as " - converted"."""
    o = Path(original)
    dest = o.with_name(f"{o.stem}{ending}{Path(output).suffix}")
    n = 1
    while dest.exists():
        dest = o.with_name(f"{o.stem}{ending}-{n}{Path(output).suffix}")
        n += 1
    tmp = Replacer.hidden(f"{dest}.{uuid.uuid4().hex}", "staged")
    try:
        verified_copy(output, tmp, progress, guard=guard)
        if before_publish:
            before_publish(str(dest))
        try:
            publish(tmp, str(dest))
        except PermissionError:
            if not guard or guard.file is None:
                raise
            guard.close()
            publish(tmp, str(dest))
    except BaseException:
        if guard:
            guard.close()
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise
    with contextlib.suppress(OSError):  # the caller may try again; the copy is safe
        os.remove(output)
    return str(dest)


def free_space_ok(path: str, needed: int, margin: float = 1.1) -> bool:
    try:
        return shutil.disk_usage(path).free >= needed * margin
    except OSError:
        return False
