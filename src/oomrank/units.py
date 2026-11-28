"""Kubernetes quantity, percentage and duration parsing, plus byte formatting."""

from __future__ import annotations

import re
from fractions import Fraction

KIB = 1024
MIB = 1024**2
GIB = 1024**3

_BINARY = {"Ki": 1024, "Mi": 1024**2, "Gi": 1024**3, "Ti": 1024**4, "Pi": 1024**5, "Ei": 1024**6}
_DECIMAL = {
    "": 1,
    "k": 1000,
    "K": 1000,
    "M": 1000**2,
    "G": 1000**3,
    "T": 1000**4,
    "P": 1000**5,
    "E": 1000**6,
}
_QUANTITY = re.compile(r"^([0-9]+(?:\.[0-9]+)?)(?:([eE][+-]?[0-9]+)|([A-Za-z]*))$")
_DURATION_PART = re.compile(r"([0-9]+)([hms])")


def _ceil(value: Fraction) -> int:
    return -((-value.numerator) // value.denominator)


def parse_memory(text: str | int) -> int:
    """Parse ``512Mi``, ``1G``, ``129e6`` or ``1048576`` into bytes (rounded up)."""
    if isinstance(text, int):
        return text
    match = _QUANTITY.match(str(text).strip())
    if not match:
        raise ValueError(f"invalid memory quantity: {text!r}")
    number, exponent, suffix = match.groups()
    if exponent:
        return _ceil(Fraction(number) * Fraction(10) ** int(exponent[1:]))
    factor = _BINARY.get(suffix) or _DECIMAL.get(suffix)
    if factor is None:
        raise ValueError(f"invalid memory quantity suffix in {text!r}")
    return _ceil(Fraction(number) * factor)


def parse_cpu(text: str | int | float) -> int:
    """Parse a CPU quantity (``500m``, ``2``, ``0.5``) into millicores."""
    raw = str(text).strip()
    if raw.endswith("m"):
        return _ceil(Fraction(raw[:-1]))
    if not re.match(r"^[0-9]+(\.[0-9]+)?$", raw):
        raise ValueError(f"invalid cpu quantity: {text!r}")
    return _ceil(Fraction(raw) * 1000)


def parse_duration(text: str | int) -> int:
    """Parse ``30s``, ``1m30s``, ``2h`` or a bare integer of seconds."""
    if isinstance(text, int):
        return text
    raw = str(text).strip()
    if raw.isdigit():
        return int(raw)
    parts = _DURATION_PART.findall(raw)
    if not parts or "".join(n + u for n, u in parts) != raw:
        raise ValueError(f"invalid duration: {text!r}")
    scale = {"h": 3600, "m": 60, "s": 1}
    return sum(int(n) * scale[u] for n, u in parts)


def format_bytes(value: int) -> str:
    """Human-readable bytes with one decimal, binary units (``1.5GiB``)."""
    sign = "-" if value < 0 else ""
    value = abs(value)
    for unit, size in (("GiB", GIB), ("MiB", MIB), ("KiB", KIB)):
        if value >= size:
            tenths = (value * 10 + size // 2) // size
            return f"{sign}{tenths // 10}.{tenths % 10}{unit}"
    return f"{sign}{value}B"


def format_quantity(value: int) -> str:
    """Exact Kubernetes-style quantity: the largest binary unit that divides the value."""
    for suffix, size in (("Gi", GIB), ("Mi", MIB), ("Ki", KIB)):
        if value and value % size == 0:
            return f"{value // size}{suffix}"
    return str(value)
