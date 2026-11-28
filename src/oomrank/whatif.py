"""What-if: edit specs, replay the same traces, and check the inversions are gone."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from .inversions import Inversion, replay_inversions
from .model import Container, Node, Pod
from .qos import pod_memory_request
from .replay import ReplayResult, replay_node
from .units import GIB, MIB, format_bytes

PRIORITY_CLASSES: Mapping[str, tuple[str, int]] = {
    "api": ("playback-critical", 1_000_000),
    "cache": ("session-standard", 100_000),
}


@dataclass(frozen=True)
class Edits:
    requests: bool = True
    priorities: bool = True
    limits: bool = True
    batch_limit: int = 3 * GIB


@dataclass(frozen=True)
class Change:
    pod: str
    field: str
    before: str
    after: str

    def line(self) -> str:
        return f"{self.pod}: {self.field} {self.before} -> {self.after}"


@dataclass(frozen=True)
class Outcome:
    result: ReplayResult
    inversions: tuple[Inversion, ...]


@dataclass(frozen=True)
class Comparison:
    node: str
    before: Outcome
    after: Outcome
    changes: tuple[Change, ...]

    @property
    def resolved(self) -> tuple[str, ...]:
        remaining = {i.pod for i in self.after.inversions}
        return tuple(sorted({i.pod for i in self.before.inversions} - remaining))

    @property
    def unresolved(self) -> tuple[str, ...]:
        remaining = {i.pod for i in self.after.inversions}
        return tuple(sorted({i.pod for i in self.before.inversions} & remaining))

    @property
    def introduced(self) -> tuple[str, ...]:
        """Pods inverted after the edits that were not inverted before."""
        before = {i.pod for i in self.before.inversions}
        return tuple(sorted({i.pod for i in self.after.inversions} - before))

    @property
    def verified(self) -> bool:
        """Every inversion it targets is gone on replay and the edits add no new ones."""
        return bool(self.before.inversions) and not self.unresolved and not self.introduced


def p99(series: Sequence[int]) -> int:
    """Nearest-rank 99th percentile: the smallest value with at least 99% of samples at or below."""
    ordered = sorted(series)
    rank = -(-99 * len(ordered) // 100)
    return ordered[rank - 1]


def _ceil_mib(value: int) -> int:
    return -(-value // MIB) * MIB


def _q(value: int | None) -> str:
    return "none" if not value else format_bytes(value)


def apply_edits(
    pods: Sequence[Pod], traces: Mapping[str, Sequence[int]], edits: Edits
) -> tuple[list[Pod], list[Change]]:
    out: list[Pod] = []
    changes: list[Change] = []
    for pod in pods:
        containers = pod.containers
        priority, priority_class = pod.priority, pod.priority_class
        if edits.requests and pod.tier == "api":
            target = _ceil_mib(p99(traces[pod.name]))
            current = pod_memory_request(pod)
            first = containers[0]
            cap = first.limits.get("memory")
            new_request = min(target, cap) if cap else target
            if current < new_request:
                requests = {**first.requests, "memory": new_request}
                containers = (replace(first, requests=requests), *containers[1:])
                changes.append(
                    Change(pod.name, "memory request", _q(current), f"{_q(new_request)} (p99)")
                )
        if edits.priorities and pod.tier in PRIORITY_CLASSES:
            name, value = PRIORITY_CLASSES[pod.tier]
            if priority < value:
                changes.append(Change(pod.name, "priority", str(priority), f"{value} ({name})"))
                priority, priority_class = value, name
        if edits.limits and pod.tier == "batch":
            limited: list[Container] = []
            for container in containers:
                if "memory" not in container.limits:
                    limits = {**container.limits, "memory": edits.batch_limit}
                    changes.append(
                        Change(pod.name, "memory limit", "none", format_bytes(edits.batch_limit))
                    )
                    container = replace(container, limits=limits)
                limited.append(container)
            containers = tuple(limited)
        out.append(
            replace(pod, containers=containers, priority=priority, priority_class=priority_class)
        )
    return out, changes


def _outcome(
    node: Node, pods: Sequence[Pod], traces: Mapping[str, Sequence[int]], p99s: Mapping[str, int]
) -> Outcome:
    result = replay_node(node, pods, traces)
    inversions = replay_inversions(result.events, {p.name: p for p in pods}, p99s)
    return Outcome(result, tuple(inversions))


def compare(
    node: Node, pods: Sequence[Pod], traces: Mapping[str, Sequence[int]], edits: Edits
) -> Comparison:
    """Replay a node before and after the edits on the same traces."""
    p99s = {p.name: p99(traces[p.name]) for p in pods}
    edited, changes = apply_edits(pods, traces, edits)
    return Comparison(
        node.name,
        _outcome(node, pods, traces, p99s),
        _outcome(node, edited, traces, p99s),
        tuple(changes),
    )
