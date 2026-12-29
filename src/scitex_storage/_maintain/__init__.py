#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Policy-driven storage maintenance (``scitex-storage maintenance run``) and the
placement check (``scitex-storage placement validate``)."""

from ._placement import check_placement
from ._policy import DEFAULT_POLICY, Policy, Rule, load_policy, parse_policy
from ._run import measure, run_policy

__all__ = [
    "DEFAULT_POLICY",
    "Policy",
    "Rule",
    "check_placement",
    "load_policy",
    "measure",
    "parse_policy",
    "run_policy",
]

# EOF
