#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tell a real copy from the source seen by another way.

A path on a storage host can be the source itself: the command runs on that
host, or the host mounts the folder. Every checksum then agrees, because the
data is compared with itself. Only a mark answers the question: a file with a
random name is written at the remote place, and it must not show up locally.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

from scitex_ssh import exec_remote

from ._archive_transport import _quote_remote_path


class SamePlaceError(RuntimeError):
    """The remote place is the source itself, or it could not be asked."""


def refuse_same_place(
    destination: str, remote_dir: str, local_dir: Path, *, runner=None
) -> None:
    """Raise unless ``remote_dir`` is shown to be another place than ``local_dir``.

    ``remote_dir`` must exist. The mark is removed again in every case.
    """
    name = f".scitex-storage-place-{uuid.uuid4().hex}"
    mark = _quote_remote_path(f"{remote_dir.rstrip('/')}/{name}")
    where = f"{destination}:{remote_dir}"
    made = exec_remote(destination, f": > {mark}", runner=runner)
    seen_here = os.path.lexists(Path(local_dir) / name)
    removed = exec_remote(destination, f"rm -f -- {mark}", runner=runner)
    if seen_here:
        raise SamePlaceError(
            f"{where} and {local_dir} are the same place: a copy there would be "
            "the source itself. Choose another place with --remote-path."
        )
    if not made.success or not removed.success:
        failed = made if not made.success else removed
        raise SamePlaceError(
            f"could not find out whether {where} is another place than "
            f"{local_dir}: writing or removing a mark there failed "
            f"(exit {failed.returncode}) {failed.stderr.strip()}"
        )


# EOF
