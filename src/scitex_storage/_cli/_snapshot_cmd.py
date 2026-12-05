#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``scitex-storage snapshot`` -- the group, with its write and read verbs attached.

Write verbs (init, create, copy, prune) live in ``_snapshot_write_cmds``;
check/prove verbs (validate, restore-test, restore, status, mark-failed) in
``_snapshot_read_cmds``. Importing them registers them on the group.
"""

from __future__ import annotations

from . import _snapshot_read_cmds, _snapshot_write_cmds  # noqa: F401  (registers verbs)
from ._snapshot_base import snapshot_group

__all__ = ["snapshot_group"]

# EOF
