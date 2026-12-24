"""Pack a folder into a tar, prove the tar holds all of it, then remove the folder.

``sweep`` deletes the folder it packed, so the tar has to hold everything:
files, hard links, links (never followed), broken links, empty folders, and each
entry's mode, owner and time. The order is that of a reclaim to another
filesystem, and the listing, hashing, comparing, publishing and removing are its
code (``_reclaim_copy``):

1. Refuse what a tar cannot hold or this user cannot remove.
2. Write the tar under a temporary name and flush it to the disk.
3. List the folder again, read the tar back, and compare every entry.
4. Give the tar its final name without overwriting anything, check once more that
   the folder is unchanged, and remove it.

A failure before the removal starts keeps the folder and removes the tar.
Extended attributes and ACLs are not kept.
"""

from __future__ import annotations

import os
import stat
import tarfile
from pathlib import Path

from ._content_verify import (
    ContentManifest,
    digest_link,
    digest_stream,
    verify_content,
)
from ._durable import sync_directory
from ._reclaim_copy import (
    ROOT,
    ReclaimCopyError,
    VerifiedCopy,
    _at,
    _content,
    _first_names,
    _listing,
    _refuse_unremovable,
    _state,
    publish,
    remove_source,
)


class SweepRefusedError(RuntimeError):
    """The folder was not swept: it is untouched, and no tar is left."""


def refuse_untarable(root: Path, listing: dict[str, os.stat_result]) -> None:
    """Refuse sockets and devices; ``tar`` skips a socket without an error."""
    for relative, info in listing.items():
        mode = info.st_mode
        if stat.S_ISSOCK(mode) or stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
            raise SweepRefusedError(
                f"{root} was not swept: a tar cannot hold the socket or device "
                f"{_at(root, relative)}."
            )


def count_files(root: Path, listing: dict[str, os.stat_result]) -> int:
    """Entries that are neither a folder nor a link to one, as ``scan`` counts."""
    return sum(
        1
        for relative, info in listing.items()
        if not stat.S_ISDIR(info.st_mode)
        and not (stat.S_ISLNK(info.st_mode) and os.path.isdir(_at(root, relative)))
    )


def _entry(mode, uid, gid, mtime, size, first, digest) -> str:
    """One entry, described the same way for the folder and for the tar."""
    return (
        f"mode {stat.S_IMODE(mode):o} owner {uid}:{gid} time {mtime!r} "
        f"size {size} same file as {first} {digest}"
    )


def _folder_entries(root: Path, listing: dict[str, os.stat_result]) -> ContentManifest:
    content = _content(root, listing, reread=False)
    first = _first_names(listing)
    entries = {}
    for relative, digest in content.digests.items():
        info = listing[relative]
        entries[relative] = _entry(
            info.st_mode,
            info.st_uid,
            info.st_gid,
            info.st_mtime,
            info.st_size if stat.S_ISREG(info.st_mode) else 0,
            first.get(relative, relative),
            digest,
        )
    return ContentManifest(digests=entries, unreadable=content.unreadable)


def _tar_entries(tar_path: Path, name: str) -> ContentManifest:
    """Every entry of the tar, read from the disk and not from the memory cache."""
    entries: dict[str, str] = {}
    files: dict[str, tuple[int, str]] = {}
    with open(tar_path, "rb") as raw:
        os.posix_fadvise(raw.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        with tarfile.open(fileobj=raw, mode="r:") as tar:
            for member in tar:
                relative = os.path.relpath(member.name, name)
                first, size = relative, 0
                if member.isreg():
                    size, digest = member.size, digest_stream(tar.extractfile(member))
                    files[relative] = size, digest
                elif member.islnk():
                    first = os.path.relpath(member.linkname, name)
                    size, digest = files.get(first, (0, "missing"))
                elif member.issym():
                    digest = digest_link(member.linkname)
                else:
                    kind = stat.S_IFDIR if member.isdir() else stat.S_IFIFO
                    digest = f"kind:{kind:o}:0"
                entries[relative] = _entry(
                    member.mode,
                    member.uid,
                    member.gid,
                    member.mtime,
                    size,
                    first,
                    digest,
                )
    return ContentManifest(digests=entries)


def _write(root: Path, listing: dict[str, os.stat_result], tar_path: Path) -> None:
    """Write every entry in sorted order, so that a folder precedes its content."""
    with open(tar_path, "xb") as raw:
        with tarfile.open(fileobj=raw, mode="w") as tar:
            for relative in sorted(listing, key=lambda name: (name != ROOT, name)):
                arcname = root.name if relative == ROOT else f"{root.name}/{relative}"
                tar.add(_at(root, relative), arcname=arcname, recursive=False)
        raw.flush()
        os.fsync(raw.fileno())


def _compare(root: Path, folder: ContentManifest, packed: ContentManifest) -> None:
    if verify_content(folder, packed).may_remove_source:
        return
    if folder.unreadable:
        name, why = next(iter(folder.unreadable.items()))
        raise SweepRefusedError(
            f"{root} was not swept: {_at(root, name)} could not be read ({why})."
        )
    names = sorted(folder.digests.keys() | packed.digests.keys())
    wrong = [n for n in names if folder.digests.get(n) != packed.digests.get(n)]
    raise SweepRefusedError(
        f"{root} was not swept: the tar differs from the folder in {len(wrong)} "
        f"place(s), the first one {_at(root, wrong[0])}."
    )


def pack_and_remove(
    root: Path, listing: dict[str, os.stat_result], temporary: Path, final: Path
) -> None:
    """Replace ``root`` by the tar ``final``, or refuse and leave it as it was."""
    changed = f"{root} was not swept: it changed while it was being packed."
    seen = _state(listing)
    written = temporary
    try:
        _refuse_unremovable(root, listing)
        _write(root, listing, temporary)
        now = _listing(root)
        if _state(now) != seen:
            raise SweepRefusedError(changed)
        _compare(root, _folder_entries(root, now), _tar_entries(temporary, root.name))
        publish(temporary, final)
        written = final
        sync_directory(final.parent)
    except BaseException as error:
        written.unlink(missing_ok=True)
        if isinstance(error, (OSError, tarfile.TarError)):
            reason = str(error).removesuffix("; nothing was copied")
            raise SweepRefusedError(f"{root} was not swept: {reason}.") from error
        raise
    try:
        remove_source(VerifiedCopy(root, final, seen))
    except ReclaimCopyError as error:  # raised before anything is removed
        final.unlink()
        raise SweepRefusedError(changed) from error


# EOF
