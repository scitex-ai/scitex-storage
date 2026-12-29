#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""One byte-size parameter type for every verb.

``tier --max-bytes 2TiB`` parsed while ``sweep-restorable --max-bytes 4TiB``
was rejected as "not a valid integer range": the two steps of the same
nightly unit disagreed about what a size is, and the sweep failed every night
on scitex-nas-03 (20 of 20). A shared type keeps every ``--max-bytes``-style
option accepting the same spellings.
"""

from __future__ import annotations

import re

import click

_SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([KMGTP]?)(?:I?B)?\s*$", re.IGNORECASE)
_POWERS = {"": 0, "K": 1, "M": 2, "G": 3, "T": 4, "P": 5}


def parse_size(value) -> int:
    """``500M``, ``1.5G``, ``2TiB``, ``4T`` or plain bytes -> bytes (binary units).

    Raises :class:`ValueError` for anything else.
    """
    if isinstance(value, bool):
        raise ValueError(f"{value!r} is not a size")
    if isinstance(value, int):
        return value
    match = _SIZE.match(str(value))
    if not match:
        raise ValueError(f"{value!r} is not a size like 500M, 1.5G or 2TiB")
    number, unit = match.groups()
    return int(float(number) * (1 << (10 * _POWERS[unit.upper()])))


class SizeType(click.ParamType):
    """A byte size: ``500M``, ``1.5G``, ``2TiB`` or plain bytes (binary units)."""

    name = "size"

    def __init__(self, min: int | None = None):  # noqa: A002 -- mirrors IntRange
        self.min = min

    def convert(self, value, param, ctx):
        try:
            size = parse_size(value)
        except ValueError as exc:
            self.fail(str(exc), param, ctx)
        if self.min is not None and size < self.min:
            self.fail(f"{value!r} is below the minimum of {self.min} bytes", param, ctx)
        return size


# EOF
