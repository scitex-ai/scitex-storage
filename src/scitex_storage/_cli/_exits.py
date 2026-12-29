#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""An exit code that carries its reason."""

from __future__ import annotations


class ReasonedExit(SystemExit):
    """Exit with ``code``; ``job run`` records ``reason``, so the alarm can name it.

    "exit 23" in an alarm sends the reader searching through logs.
    """

    def __init__(self, code: int, reason: str) -> None:
        super().__init__(code)
        self.reason = reason


# EOF
