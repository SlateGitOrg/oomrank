"""Shared test helpers."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from oomrank.model import Pod, pod_from_dict

FIXTURES = Path(__file__).parent / "fixtures"
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def squash(text: str) -> str:
    """Strip ANSI codes and collapse whitespace so CLI output compares the same on any runner."""
    return re.sub(r"\s+", " ", _ANSI.sub("", text)).strip()


def pods_from_yaml(name: str) -> dict[str, Pod]:
    data = yaml.safe_load((FIXTURES / name).read_text(encoding="utf-8"))
    return {p["name"]: pod_from_dict(p) for p in data["pods"]}
