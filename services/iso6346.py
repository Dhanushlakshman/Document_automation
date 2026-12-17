"""ISO 6346 container number check (4 letters + 6 digits + check digit)."""
from __future__ import annotations

import re

_PATTERN = re.compile(r"^[A-Z]{3}[UJZ][0-9]{7}$")


def _letter_values() -> dict[str, int]:
    values, v = {}, 10
    for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        if v % 11 == 0:  # 11, 22, 33 are skipped
            v += 1
        values[ch] = v
        v += 1
    return values


_VALUES = _letter_values()


def normalise(number: str) -> str:
    return re.sub(r"[\s\-]", "", (number or "")).upper()


def check_digit(first10: str) -> int:
    total = sum((_VALUES[c] if c.isalpha() else int(c)) * (2 ** i) for i, c in enumerate(first10))
    return total % 11 % 10


def is_valid(number: str) -> bool:
    n = normalise(number)
    return bool(_PATTERN.match(n)) and check_digit(n[:10]) == int(n[10])


def display(number: str) -> str:
    """BMOU2252750 -> 'BMOU 2252750' (how the client's documents print it)."""
    n = normalise(number)
    return f"{n[:4]} {n[4:]}" if len(n) == 11 else number
