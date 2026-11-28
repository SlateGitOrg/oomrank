"""Per-second replay of working-set traces with three separate kill paths.

Within one second the order is: container-limit OOMKill, kernel OOM (immediate), then the kubelet
check, which only runs on housekeeping ticks. A killed pod is gone for the rest of the replay.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass

from .kubelet import EvictionManager, pick_eviction_victim, rank_for_eviction
from .model import Node, Pod
from .oomscore import badness, pod_oom_score_adj
from .qos import pod_memory_limit
from .units import format_bytes

CONTAINER_LIMIT = "container-limit"
KUBELET = "kubelet"
KERNEL = "kernel"


@dataclass(frozen=True)
class Event:
    """One kill. ``node_before``/``node_after`` are the pod working-set totals around it."""

    t: int
    node: str
    pod: str
    mechanism: str
    reason: str
    usage: int
    oom_score_adj: int
    node_before: int
    node_after: int
    badness: int | None = None
    rank: int | None = None
    rank_of: int | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    def line(self) -> str:
        extra = ""
        if self.mechanism == KERNEL:
            extra = f" adj={self.oom_score_adj} badness={self.badness}"
        elif self.mechanism == KUBELET:
            extra = f" rank={self.rank}/{self.rank_of}"
        return (
            f"t={self.t:05d} {self.node} {self.mechanism:<15} {self.pod:<16} "
            f"ws={format_bytes(self.usage)}{extra}  {self.reason}"
        )


@dataclass(frozen=True)
class ReplayResult:
    node: str
    seconds: int
    events: tuple[Event, ...]
    peak_pod_ws: int
    peak_t: int

    @property
    def first(self) -> Event | None:
        return self.events[0] if self.events else None


def replay_node(
    node: Node,
    pods: Sequence[Pod],
    traces: Mapping[str, Sequence[int]],
    *,
    seconds: int | None = None,
) -> ReplayResult:
    """Replay one node; ``traces`` maps pod name to bytes of working set, one value per second."""
    missing = [p.name for p in pods if p.name not in traces]
    if missing:
        raise ValueError(f"no trace for pods: {', '.join(sorted(missing))}")
    length = min(len(traces[p.name]) for p in pods) if pods else 0
    total_seconds = length if seconds is None else min(seconds, length)

    by_name = {p.name: p for p in sorted(pods, key=lambda p: p.name)}
    adj = {name: pod_oom_score_adj(p, node.capacity) for name, p in by_name.items()}
    limits = {name: pod_memory_limit(p) for name, p in by_name.items()}
    manager = EvictionManager(node)
    alive = set(by_name)
    events: list[Event] = []
    peak, peak_t = 0, 0

    def kill(t: int, name: str, ws: dict[str, int], **fields: object) -> None:
        before = sum(ws.values())
        usage = ws.pop(name)
        alive.discard(name)
        after = sum(ws.values())
        events.append(
            Event(
                t=t,
                node=node.name,
                pod=name,
                usage=usage,
                oom_score_adj=adj[name],
                node_before=before,
                node_after=after,
                **fields,  # type: ignore[arg-type]
            )
        )

    for t in range(total_seconds):
        ws = {name: traces[name][t] for name in by_name if name in alive}
        total = sum(ws.values())
        if total > peak:
            peak, peak_t = total, t

        for name in list(ws):
            limit = limits[name]
            if limit is not None and ws[name] > limit:
                reason = (
                    f"working set {format_bytes(ws[name])} above memory limit {format_bytes(limit)}"
                )
                kill(t, name, ws, mechanism=CONTAINER_LIMIT, reason=reason)

        while ws and sum(ws.values()) >= node.allocatable:
            scores = {n: badness(w, adj[n], node.allocatable) for n, w in ws.items()}
            victim = max(scores, key=lambda n: (scores[n], n))
            reason = (
                f"pod working set {format_bytes(sum(ws.values()))} reached allocatable "
                f"{format_bytes(node.allocatable)} between kubelet checks"
            )
            kill(t, victim, ws, mechanism=KERNEL, reason=reason, badness=scores[victim])

        if ws and t % node.housekeeping_interval == 0:
            trigger = manager.check(t, sum(ws.values()))
            if trigger is not None:
                ranked = rank_for_eviction([by_name[n] for n in ws], ws)
                picked = pick_eviction_victim(ranked)
                if picked is not None:
                    position, entry = picked
                    reason = (
                        f"{trigger.kind} threshold {trigger.threshold} met: {trigger.signal} "
                        f"{format_bytes(trigger.observed)} < {format_bytes(trigger.limit)}"
                    )
                    kill(
                        t,
                        entry.pod.name,
                        ws,
                        mechanism=KUBELET,
                        reason=reason,
                        rank=position,
                        rank_of=len(ranked),
                    )

    return ReplayResult(node.name, total_seconds, tuple(events), peak, peak_t)
