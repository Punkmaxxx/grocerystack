"""Small numeric helpers matching JavaScript rounding/truncation semantics.

Python's built-in round() uses bankers rounding (half-to-even), while the web
and desktop models in this suite must agree with JavaScript Math.round()
(half toward +infinity) for quantity/money rounding parity.
"""
from __future__ import annotations

import math


def js_round(value, ndigits=0):
    """Mirror JS Math.round(value * 10**n) / 10**n (half toward +inf)."""
    try:
        x = float(value or 0)
    except (TypeError, ValueError):
        x = 0.0
    if ndigits <= 0:
        return int(math.floor(x + 0.5))
    factor = 10.0 ** ndigits
    return math.floor(x * factor + 0.5) / factor


def r2(value):
    return js_round(value, 2)


def r1(value):
    return js_round(value, 1)


def trunc_int(value, default=0):
    """Mirror JS Math.trunc(Number(value) || default) for integer fields."""
    try:
        x = float(value)
    except (TypeError, ValueError):
        x = float(default)
    if not math.isfinite(x):
        x = float(default)
    return int(math.trunc(x))
