"""Priority inversions: a more important pod ranked or killed ahead of a less important one."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from .kubelet import RankedPod
from .model import Pod
from .qos import BEST_EFFORT, GUARANTEED, pod_memory_request, qos_class
from .replay import Event

MISSING_REQUEST = "missing-request"
BEST_EFFORT_POD = "besteffort"
REQUEST_BELOW_P99 = "request-below-p99"
ABOVE_REQUEST = "usage-above-request"
FAR_BELOW_P99 = 2  # a request under half of p99 usage counts as "far below"


@dataclass(frozen=True)
class Inversion:
    pod: str
    ahead_of: tuple[str, ...]
    cause: str
    node: str = ""
    t: int | None = None
    mechanism: str = "rank"

    def to_dict(self) -> dict[str, object]:
        return {
            "pod": self.pod,
            "ahead_of": list(self.ahead_of),
            "cause": self.cause,
            "node": self.node,
            "t": self.t,
            "mechanism": self.mechanism,
        }


def more_important(a: Pod, b: Pod) -> bool:
    """Higher priority, or equal priority where only ``a`` is intended to be Guaranteed."""
    if a.priority != b.priority:
        return a.priority > b.priority
    return a.intended_qos == GUARANTEED and b.intended_qos != GUARANTEED


def cause_of(pod: Pod, usage_hint: int | None = None) -> str:
    """Why the pod is exposed: no request, BestEffort, a request far below p99, or plain overage."""
    qos = qos_class(pod)
    request = pod_memory_request(pod)
    if qos == BEST_EFFORT:
        return BEST_EFFORT_POD
    if request == 0:
        return MISSING_REQUEST
    reference = pod.p99 if pod.p99 is not None else usage_hint
    if reference is not None and request * FAR_BELOW_P99 < reference:
        return REQUEST_BELOW_P99
    return ABOVE_REQUEST


def rank_inversions(ranked: Sequence[RankedPod], node: str = "") -> list[Inversion]:
    """Inversions in an eviction order: ``pod`` is ranked before less important pods."""
    found: list[Inversion] = []
    for i, entry in enumerate(ranked):
        behind = tuple(
            later.pod.name for later in ranked[i + 1 :] if more_important(entry.pod, later.pod)
        )
        if behind:
            found.append(
                Inversion(entry.pod.name, behind, cause_of(entry.pod, entry.usage), node=node)
            )
    return found


def replay_inversions(
    events: Sequence[Event],
    pods: Mapping[str, Pod],
    p99: Mapping[str, int] | None = None,
) -> list[Inversion]:
    """Inversions in a replay: a kubelet or kernel victim while a less important pod was alive.

    Container-limit kills are the pod's own limit being reached, so they are not inversions.
    """
    p99 = p99 or {}
    dead: set[str] = set()
    found: list[Inversion] = []
    for event in events:
        victim = pods[event.pod]
        if event.mechanism != "container-limit":
            behind = tuple(
                sorted(
                    other.name
                    for other in pods.values()
                    if other.name not in dead
                    and other.name != victim.name
                    and more_important(victim, other)
                )
            )
            if behind:
                hint = p99.get(victim.name, event.usage)
                found.append(
                    Inversion(
                        victim.name,
                        behind,
                        cause_of(victim, hint),
                        node=event.node,
                        t=event.t,
                        mechanism=event.mechanism,
                    )
                )
        dead.add(event.pod)
    return found
