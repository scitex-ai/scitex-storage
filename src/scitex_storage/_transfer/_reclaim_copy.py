"""Cross-filesystem half of a reclaim: copy, compare the content, then remove.

A move between filesystems is a copy followed by a DELETE, so the delete must
rest on the content and never on a count or a size. The order is fixed:

1. ``copy_verified`` refuses a source it could not remove or fully read, copies
   it to a temporary name beside the destination (holes kept), flushes that
   filesystem, hashes every entry on both sides, and publishes the copy under
   its final name without overwriting anything.
2. The caller records the move.
3. ``remove_source`` checks that the source is still what was hashed, and only
   then removes it.

Any failure in step 1 leaves the source whole and removes the temporary copy.

A destination such as exFAT holds no modes, owners, links or exact times. The
data still moves; whatever the copy does not hold is returned, so that the
manifest keeps it and a restore can put it back.
"""

from __future__ import annotations

import base64
import errno
import os
import shutil
import stat
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from ._content_verify import ContentManifest, digest_file, verify_content
from ._durable import rename_noreplace

#: The tree's own root, as a relative path.
ROOT = "."


class ReclaimCopyError(OSError):
    """A cross-filesystem copy that must not lead to removing its source."""


@dataclass(frozen=True)
class VerifiedCopy:
    """A published copy whose content equals ``source`` as listed in ``seen``."""

    source: Path
    destination: Path
    seen: dict[str, tuple]
    #: What the destination does not hold: relative path -> metadata.
    metadata: dict[str, dict] = field(default_factory=dict)


def _at(root: Path, relative: str) -> Path:
    return root if relative == ROOT else root / relative


def _listing(root: Path) -> dict[str, os.stat_result]:
    """Every entry of a file or tree, links not followed. Any error propagates."""

    def failed(error: OSError) -> None:
        raise error

    entries = {ROOT: os.lstat(root)}
    if stat.S_ISDIR(entries[ROOT].st_mode):
        for parent, folders, files in os.walk(root, onerror=failed):
            for name in folders + files:
                full = os.path.join(parent, name)
                entries[os.path.relpath(full, root)] = os.lstat(full)
    return entries


def _state(listing: dict[str, os.stat_result]) -> dict[str, tuple]:
    """What changes when anybody touches an entry. Reading changes none of it."""
    return {
        relative: (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )
        for relative, info in listing.items()
    }


def _refuse_unremovable(root: Path, listing: dict[str, os.stat_result]) -> None:
    """Refuse up front what could only fail, or do harm, in the middle."""
    if not os.access(root.parent, os.W_OK | os.X_OK):
        raise ReclaimCopyError(f"no permission to remove {root}; nothing was copied")
    device = listing[ROOT].st_dev
    parents = {os.path.dirname(relative) or ROOT for relative in listing}
    for relative, info in listing.items():
        if info.st_dev != device:
            raise ReclaimCopyError(
                f"another filesystem is mounted inside the source at "
                f"{_at(root, relative)}; nothing was copied"
            )
        if (
            stat.S_ISDIR(info.st_mode)
            and relative in parents
            and not os.access(_at(root, relative), os.R_OK | os.W_OK | os.X_OK)
        ):
            raise ReclaimCopyError(
                f"no permission to empty {_at(root, relative)}; nothing was copied"
            )


def _holds_metadata(directory: Path, owner: tuple[int, int]) -> bool:
    """Measure whether files in ``directory`` keep modes, links and owners."""
    probe = directory / f".probe-{uuid.uuid4().hex}"
    link = probe.with_name(probe.name + "-link")
    try:
        probe.touch(mode=0o600)
        os.symlink("target", link)
        link.unlink()
        os.link(probe, link)
        os.chmod(probe, 0o640)
        if os.geteuid() == 0:
            os.chown(probe, *owner)
        return stat.S_IMODE(probe.stat().st_mode) == 0o640
    except OSError as exc:
        if exc.errno in (errno.EPERM, errno.ENOTSUP, errno.ENOSYS, errno.EINVAL):
            return False
        raise
    finally:
        link.unlink(missing_ok=True)
        probe.unlink(missing_ok=True)


def _run(command: list[str], what: str) -> None:
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise ReclaimCopyError(f"{what} failed: {result.stderr.strip()[:300]}")


def _content(root: Path, listing: dict[str, os.stat_result], *, reread: bool):
    """Hash every entry; folders and special files are compared by their kind.

    ``reread`` drops a file's pages from the memory cache first, so that the
    copy is read from its filesystem and not from what was just written.
    """
    digests: dict[str, str] = {}
    unreadable: dict[str, str] = {}
    for relative, info in listing.items():
        full = str(_at(root, relative))
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
            digests[relative] = f"kind:{stat.S_IFMT(info.st_mode):o}:{info.st_rdev}"
            continue
        try:
            if reread and stat.S_ISREG(info.st_mode):
                descriptor = os.open(full, os.O_RDONLY | os.O_NOFOLLOW)
                try:
                    os.posix_fadvise(descriptor, 0, 0, os.POSIX_FADV_DONTNEED)
                finally:
                    os.close(descriptor)
            digests[relative] = digest_file(full)
        except OSError as exc:
            unreadable[relative] = f"{type(exc).__name__}: {exc}"
    return ContentManifest(digests=digests, unreadable=unreadable)


def _xattrs(path: Path) -> dict[str, str]:
    """Extended attributes, or none where the filesystem has no such thing."""
    try:
        return {
            name: base64.b64encode(
                os.getxattr(path, name, follow_symlinks=False)
            ).decode("ascii")
            for name in os.listxattr(path, follow_symlinks=False)
        }
    except OSError as exc:
        if exc.errno in (errno.ENOTSUP, errno.ENODATA, errno.EPERM):
            return {}
        raise


def _first_names(listing: dict[str, os.stat_result]) -> dict[str, str]:
    """Relative path -> the first name of the same file, for hard links only."""
    first: dict[tuple[int, int], str] = {}
    return {
        relative: first.setdefault((info.st_dev, info.st_ino), relative)
        for relative, info in sorted(listing.items())
        if stat.S_ISREG(info.st_mode) and info.st_nlink > 1
    }


def _missing_metadata(
    source: Path,
    sources: dict[str, os.stat_result],
    copy: Path,
    copies: dict[str, os.stat_result],
) -> dict[str, dict]:
    """What the source has and the copy does not, per relative path."""
    source_names, copy_names = _first_names(sources), _first_names(copies)
    missing: dict[str, dict] = {}
    for relative, info in sources.items():
        got = copies[relative]
        lost: dict = {}
        if not stat.S_ISLNK(info.st_mode) and stat.S_IMODE(info.st_mode) != (
            stat.S_IMODE(got.st_mode)
        ):
            lost["mode"] = stat.S_IMODE(info.st_mode)
        if (info.st_uid, info.st_gid) != (got.st_uid, got.st_gid):
            lost["owner"] = [info.st_uid, info.st_gid]
        if info.st_mtime_ns != got.st_mtime_ns:
            lost["mtime_ns"] = info.st_mtime_ns
        first = source_names.get(relative, relative)
        if first != relative and copy_names.get(relative) != first:
            lost["hard_link_to"] = first
        wanted = _xattrs(_at(source, relative))
        held = _xattrs(_at(copy, relative)) if wanted else {}
        attributes = {k: v for k, v in wanted.items() if held.get(k) != v}
        if attributes:
            lost["xattrs"] = attributes
        if lost:
            missing[relative] = lost
    return missing


def apply_metadata(root: Path, metadata: dict[str, dict]) -> list[str]:
    """Put recorded metadata back; return one line for each part refused.

    Folders come after their content, because writing inside a folder changes
    its time and a read-only mode would block the work below it.
    """
    refused: list[str] = []

    def attempt(relative: str, what: str, action) -> None:
        try:
            action()
        except OSError as exc:
            refused.append(f"{relative}: {what}: {exc.strerror or exc}")

    def relink(relative: str) -> None:
        full = _at(root, relative)
        first = _at(root, metadata[relative]["hard_link_to"])
        parent = os.lstat(full.parent)
        temporary = full.with_name(f".link-{uuid.uuid4().hex}")
        os.link(first, temporary)
        os.replace(temporary, full)
        os.utime(full.parent, ns=(parent.st_atime_ns, parent.st_mtime_ns))

    for relative in metadata:
        if "hard_link_to" in metadata[relative]:
            attempt(relative, "hard link", lambda name=relative: relink(name))
    for relative in sorted(metadata, key=lambda name: (name == ROOT, -name.count("/"))):
        lost, full = metadata[relative], _at(root, relative)
        if "owner" in lost:
            attempt(
                relative,
                "owner",
                lambda: os.chown(full, *lost["owner"], follow_symlinks=False),
            )
        for name, value in lost.get("xattrs", {}).items():
            attempt(
                relative,
                f"attribute {name}",
                lambda: os.setxattr(
                    full, name, base64.b64decode(value), follow_symlinks=False
                ),
            )
        if "mtime_ns" in lost:
            attempt(
                relative,
                "time",
                lambda: os.utime(
                    full,
                    ns=(lost["mtime_ns"], lost["mtime_ns"]),
                    follow_symlinks=False,
                ),
            )
        if "mode" in lost:
            attempt(relative, "mode", lambda: os.chmod(full, lost["mode"]))
    return refused


def publish(temporary: Path, destination: Path) -> None:
    """Rename without overwriting, also where the kernel call is not supported.

    NFS refuses the no-replace flag. There the name is checked right before a
    plain rename; the folder belongs to this one run, so nobody else writes it.
    """
    try:
        rename_noreplace(temporary, destination)
        return
    except NotImplementedError:
        pass
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.ENOSYS, errno.ENOTSUP):
            raise
    if os.path.lexists(destination):
        raise FileExistsError(errno.EEXIST, "File exists", str(destination))
    os.rename(temporary, destination)


def _discard(temporary: Path) -> None:
    """Remove this run's own unfinished copy, never anything else."""
    if temporary.is_dir() and not temporary.is_symlink():
        shutil.rmtree(temporary)
    else:
        temporary.unlink(missing_ok=True)


def copy_verified(
    source: Path,
    destination: Path,
    *,
    recorded: dict[str, dict] | None = None,
    holds_metadata: bool | None = None,
) -> VerifiedCopy:
    """Copy ``source`` to ``destination`` and prove the content is the same.

    The source is not touched. ``recorded`` is metadata from an earlier copy to
    put on this one. ``holds_metadata`` is measured when None.
    """
    cp, sync = shutil.which("cp"), shutil.which("sync")
    if cp is None or sync is None:
        raise ReclaimCopyError("cp and sync are needed for a cross-filesystem move")
    sources = _listing(source)
    _refuse_unremovable(source, sources)
    if holds_metadata is None:
        root = sources[ROOT]
        holds_metadata = _holds_metadata(destination.parent, (root.st_uid, root.st_gid))
    temporary = destination.parent / f".partial-{uuid.uuid4().hex}"
    how = ["-a"] if holds_metadata else ["-R", "-P"]
    try:
        # Sparse files stay sparse: a 64 GiB file holding a few KiB must not
        # fill the destination (2026-12-04: 31 GiB freed became 610 GiB).
        _run(
            [cp, *how, "--sparse=always", "-T", "--", str(source), str(temporary)],
            f"copy {source} -> {destination}",
        )
        _run([sync, "-f", str(temporary)], f"flush of {destination}")
        copies = _listing(temporary)
        verdict = verify_content(
            _content(source, sources, reread=False),
            _content(temporary, copies, reread=True),
        )
        if not verdict.may_remove_source:
            raise ReclaimCopyError(
                f"copy {source} -> {destination} does not match the source; "
                f"source kept: {verdict.evidence}"
            )
        seen = _state(sources)
        if _state(_listing(source)) != seen:
            raise ReclaimCopyError(f"{source} changed while it was copied; source kept")
        metadata = _missing_metadata(source, sources, temporary, copies)
        # What an earlier copy could not hold is not on this source either.
        for relative, lost in (recorded or {}).items():
            metadata[relative] = {**metadata.get(relative, {}), **lost}
        publish(temporary, destination)
    except BaseException:
        _discard(temporary)
        raise
    return VerifiedCopy(source, destination, seen, metadata)


def remove_source(copy: VerifiedCopy) -> None:
    """Remove the source of a verified copy, if it is still what was hashed."""
    if _state(_listing(copy.source)) != copy.seen:
        raise ReclaimCopyError(
            f"{copy.source} changed after it was copied; source kept, and the "
            f"copy stays at {copy.destination}"
        )
    if copy.source.is_dir() and not copy.source.is_symlink():
        shutil.rmtree(copy.source)
    else:
        copy.source.unlink()


# EOF
