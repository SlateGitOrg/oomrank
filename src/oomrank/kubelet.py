"""Node-pressure eviction: threshold parsing, signals and the pod ranking."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from fractions import Fraction

from .model import Node, Pod
from .qos import pod_memory_request
from .units import parse_memory

MEMORY_AVAILABLE = "memory.available"
ALLOCATABLE_AVAILABLE = "allocatableMemory.available"
_THRESHOLD = re.compile(r"^\s*([A-Za-z.]+)\s*<\s*([0-9.]+(?:%|[A-Za-z]*))\s*$")


@dataclass(frozen=True)
class Threshold:
    """``signal < value`` where value is bytes or a percentage of the signal's capacity."""

    signal: str
    text: str
    absolute: int | None
    percent: Fraction | None
    soft: bool = False
    grace: int = 0

    def limit(self, capacity: int) -> int:
        if self.absolute is not None:
            return self.absolute
        assert self.percent is not None
        return capacity * self.percent.numerator // (self.percent.denominator * 100)

    def __str__(self) -> str:
        return f"{self.signal}<{self.text}"


def parse_threshold(text: str, *, soft: bool = False, grace: int = 0) -> Threshold:
    """Parse ``memory.available<500Mi`` or ``memory.available<5%`` (decimal percents allowed)."""
    match = _THRESHOLD.match(text)
    if not match:
        raise ValueError(f"invalid eviction threshold: {text!r}")
    signal, value = match.groups()
    if signal not in (MEMORY_AVAILABLE, ALLOCATABLE_AVAILABLE):
        raise ValueError(f"unsupported eviction signal: {signal!r}")
    if value.endswith("%"):
        try:
            percent = Fraction(value[:-1])
        except (ValueError, ZeroDivisionError):
            raise ValueError(f"invalid percentage in {text!r}") from None
        if not 0 < percent <= 100:
            raise ValueError(f"percentage out of range in {text!r}")
        return Threshold(signal, value, None, percent, soft, grace)
    return Threshold(signal, value, parse_memory(value), None, soft, grace)


@dataclass(frozen=True)
class Trigger:
    """An eviction threshold that is met."""

    threshold: Threshold
    signal: str
    observed: int
    limit: int

    @property
    def kind(self) -> str:
        return "soft" if self.threshold.soft else "hard"


class EvictionManager:
    """Evaluates hard and soft thresholds at kubelet housekeeping ticks.

    ``memory.available`` thresholds are evaluated against both signals the kubelet computes:
    ``memory.available`` (capacity minus node working set) and ``allocatableMemory.available``
    (allocatable minus pod working set). An ``allocatableMemory.available`` threshold only applies
    to the second signal. Applying the same band to ``allocatableMemory.available`` is a modelling
    choice: a stock kubelet configuration evaluates that signal against ``<0``.
    """

    def __init__(self, node: Node) -> None:
        self.node = node
        self.thresholds: list[Threshold] = [parse_threshold(t) for t in node.eviction_hard]
        for text in node.eviction_soft:
            signal = text.split("<", 1)[0].strip()
            if signal not in node.eviction_soft_grace:
                raise ValueError(f"soft threshold {text!r} needs a grace period")
            grace = node.eviction_soft_grace[signal]
            self.thresholds.append(parse_threshold(text, soft=True, grace=grace))
        self._since: dict[tuple[str, str], int] = {}

    def signals(self, pod_working_set: int) -> dict[str, int]:
        node_ws = pod_working_set + self.node.system_usage
        return {
            MEMORY_AVAILABLE: self.node.capacity - node_ws,
            ALLOCATABLE_AVAILABLE: self.node.allocatable - pod_working_set,
        }

    def _capacity_for(self, signal: str) -> int:
        return self.node.capacity if signal == MEMORY_AVAILABLE else self.node.allocatable

    def _evaluated(self, threshold: Threshold) -> list[str]:
        if threshold.signal == MEMORY_AVAILABLE:
            return [MEMORY_AVAILABLE, ALLOCATABLE_AVAILABLE]
        return [ALLOCATABLE_AVAILABLE]

    def check(self, t: int, pod_working_set: int) -> Trigger | None:
        """Return the threshold that fires at second ``t``, hard thresholds first."""
        observed = self.signals(pod_working_set)
        soft_hit: Trigger | None = None
        for threshold in self.thresholds:
            for signal in self._evaluated(threshold):
                limit = threshold.limit(self._capacity_for(signal))
                key = (str(threshold), signal)
                if observed[signal] >= limit:
                    self._since.pop(key, None)
                    continue
                trigger = Trigger(threshold, signal, observed[signal], limit)
                if not threshold.soft:
                    return trigger
                since = self._since.setdefault(key, t)
                if t - since >= threshold.grace and soft_hit is None:
                    soft_hit = trigger
        return soft_hit


@dataclass(frozen=True)
class RankedPod:
    pod: Pod
    usage: int
    request: int

    @property
    def over(self) -> int:
        return self.usage - self.request

    @property
    def exceeds(self) -> bool:
        return self.usage > self.request


def rank_for_eviction(pods: Iterable[Pod], usage: Mapping[str, int]) -> list[RankedPod]:
    """Order pods as the kubelet's memory-pressure ranking does.

    Pods whose usage exceeds their request come first, then lower priority first, then the larger
    usage minus request. The pod name is the final tie-break so the order is total.
    """
    ranked = [RankedPod(p, usage[p.name], pod_memory_request(p)) for p in pods if p.name in usage]
    ranked.sort(key=lambda r: (not r.exceeds, r.pod.priority, -r.over, r.pod.name))
    return ranked


def pick_eviction_victim(ranked: list[RankedPod]) -> tuple[int, RankedPod] | None:
    """First pod in rank order that the kubelet may evict (critical pods never are)."""
    for position, entry in enumerate(ranked, start=1):
        if not entry.pod.critical:
            return position, entry
    return None
