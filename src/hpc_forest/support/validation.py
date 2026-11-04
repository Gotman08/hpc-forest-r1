"""Reject ambiguous or non-finite numbers at configuration and accounting boundaries.

Also evidence-ID lists (unique_ids): distinct strings, each allowed or of bounded length.
"""

from __future__ import annotations

import math

from ..core import ForestError


def require_integer(value, name: str, *, minimum: int = 0, maximum: int | None = None) -> int:
    if type(value) is not int:
        raise ForestError(f"{name} must be an integer")
    if value < minimum or (maximum is not None and value > maximum):
        raise ForestError(f"{name} is outside its allowed range")
    return value


def finite_number(value) -> bool:
    """An int or float, never bool, that converts to a finite float."""
    try:
        return type(value) in {int, float} and math.isfinite(value)
    except OverflowError:
        return False


def require_finite_number(value, name: str) -> int | float:
    if not finite_number(value):
        raise ForestError(f"{name} must be a finite number")
    return value


def positive_number(value) -> bool:
    """Finite int or float above zero, never bool; unlike finite_number, OverflowError escapes."""
    return type(value) in {int, float} and math.isfinite(value) and value > 0


def unique_ids(value, maximum: int, *, minimum: int = 0, allowed=None,
               max_length: int | None = None) -> bool:
    """A list of minimum to maximum distinct strings, each in allowed, else 1 to max_length long."""
    if allowed is None and max_length is None:
        raise TypeError("unique_ids needs allowed or max_length")
    if not isinstance(value, list) or len(value) < minimum or len(value) > maximum:
        return False
    if allowed is not None:  # An empty allowance is real: it admits no ID.
        valid = all(isinstance(v, str) and v in allowed for v in value)
    else:
        valid = all(isinstance(v, str) and 0 < len(v) <= max_length for v in value)
    return valid and len(set(value)) == len(value)  # set() only ever sees strings
