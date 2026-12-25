#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tell a real copy from the source seen by another way.

A path on a storage host can be the source itself: the command runs on that
host, or the host mounts the folder. Every checksum then agrees, because the
data is compared with itself. Only a mark answers the question: a file with a
random name is written at the remote place, and it must not show up locally,
neither in the source nor in any folder below it: a copy inside the source goes
when the source goes.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

from scitex_ssh import exec_remote

from ._archive_transport import _quote_remote_path


class SamePlaceError(RuntimeError):
    """The remote place is, or lies in, the source; or it could not be asked."""


def _folder_with(name: str, root: Path, whole_tree: bool) -> str | None:
    """The folder at or below ``root`` that holds ``name``. Walk errors raise."""
    if os.path.lexists(root / name):
        return str(root)
    if not whole_tree:
        return None

    def failed(exc: OSError) -> None:
        raise exc

    for folder, _dirs, _files in os.walk(root, onerror=failed):
        # Ask for the name itself: over NFS a listing may be an old one.
        if os.path.lexists(os.path.join(folder, name)):
            return folder
    return None


def refuse_same_place(
    destination: str,
    remote_dir: str,
    *local_dirs: Path,
    whole_tree: bool = True,
    runner=None,
) -> None:
    """Raise unless ``remote_dir`` is shown to lie outside every ``local_dirs``.

    ``remote_dir`` must exist. The mark is removed again in every case.
    ``whole_tree=False`` looks only directly in the given folders: that is
    enough for a single file, whose folder is not what would be deleted.
    """
    name = f".scitex-storage-place-{uuid.uuid4().hex}"
    mark = _quote_remote_path(f"{remote_dir.rstrip('/')}/{name}")
    where = f"{destination}:{remote_dir}"
    made = exec_remote(destination, f": > {mark}", runner=runner)
    seen = blind = None
    try:
        for local in map(Path, local_dirs):
            seen = _folder_with(name, local, whole_tree)
            if seen:
                break
    except OSError as exc:
        blind = exc
    finally:
        removed = exec_remote(destination, f"rm -f -- {mark}", runner=runner)
    if seen:
        how = "are the same place" if seen == str(local) else "overlap"
        raise SamePlaceError(
            f"{where} and {local} {how}: the mark written there shows up in "
            f"{seen}, so deleting the source would delete the copy. Choose "
            "another place with --remote-path."
        )
    if blind is not None:
        raise SamePlaceError(
            f"could not find out whether {where} lies inside {local}: {blind}"
        )
    if not made.success or not removed.success:
        failed = made if not made.success else removed
        raise SamePlaceError(
            f"could not find out whether {where} is another place than "
            f"{', '.join(map(str, local_dirs))}: writing or removing a mark there failed "
            f"(exit {failed.returncode}) {failed.stderr.strip()}"
        )


# EOF
