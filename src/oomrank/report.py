"""Plain-text rendering for the CLI."""

from __future__ import annotations

from collections.abc import Sequence

from .inversions import Inversion, rank_inversions
from .kubelet import RankedPod, rank_for_eviction
from .model import Node, Pod
from .oomscore import badness, pod_oom_score_adj
from .qos import pod_memory_request, qos_class
from .replay import ReplayResult
from .units import format_bytes
from .whatif import Comparison


def _signed(value: int) -> str:
    return ("+" if value >= 0 else "-") + format_bytes(abs(value))


def kernel_order(
    node: Node, pods: Sequence[Pod], usage: dict[str, int]
) -> list[tuple[Pod, int, int]]:
    """Pods by descending kernel badness: (pod, oom_score_adj, badness)."""
    rows = []
    for pod in pods:
        adj = pod_oom_score_adj(pod, node.capacity)
        rows.append((pod, adj, badness(usage[pod.name], adj, node.allocatable)))
    rows.sort(key=lambda r: (-r[2], r[0].name))
    return rows


def _rank_parts(node: Node, pods: Sequence[Pod]):
    usage = {p.name: p.usage for p in pods if p.usage is not None}
    missing = [p.name for p in pods if p.name not in usage]
    if missing:
        raise ValueError(f"pods without usage: {', '.join(sorted(missing))}")
    ranked = rank_for_eviction(pods, usage)
    kernel = kernel_order(node, pods, usage)
    kernel_ranked = [RankedPod(p, usage[p.name], pod_memory_request(p)) for p, _, _ in kernel]
    return (
        usage,
        ranked,
        kernel,
        rank_inversions(ranked, node.name),
        rank_inversions(kernel_ranked, node.name),
    )


def rank_to_dict(node: Node, pods: Sequence[Pod]) -> dict[str, object]:
    """The same two orders and inversions that ``render_rank`` prints, as plain data."""
    usage, ranked, kernel, kubelet_inv, kernel_inv = _rank_parts(node, pods)
    return {
        "node": node.name,
        "capacity": node.capacity,
        "allocatable": node.allocatable,
        "working_set": sum(usage.values()),
        "kubelet_order": [
            {
                "rank": i + 1,
                "pod": e.pod.name,
                "usage": e.usage,
                "request": e.request,
                "over": e.over,
            }
            for i, e in enumerate(ranked)
        ],
        "kernel_order": [
            {
                "rank": i + 1,
                "pod": pod.name,
                "qos": qos_class(pod),
                "oom_score_adj": adj,
                "badness": score,
            }
            for i, (pod, adj, score) in enumerate(kernel)
        ],
        "kubelet_inversions": [i.to_dict() for i in kubelet_inv],
        "kernel_inversions": [i.to_dict() for i in kernel_inv],
    }


def render_rank(node: Node, pods: Sequence[Pod]) -> str:
    usage, ranked, kernel, kubelet_inv, kernel_inv = _rank_parts(node, pods)
    total = sum(usage.values())
    lines = [
        f"{node.name}  capacity {format_bytes(node.capacity)}  "
        f"allocatable {format_bytes(node.allocatable)}  pod working set {format_bytes(total)}",
        "",
    ]
    left_head = f"{'#':>2}  {'KUBELET EVICTION ORDER':<24}{'usage':>9}{'request':>10}{'over':>10}"
    right_head = f"{'#':>2}  {'KERNEL OOM ORDER':<20}{'qos':<11}{'adj':>5}{'badness':>8}"
    lines += [left_head + "   " + right_head]
    for i, entry in enumerate(ranked):
        left = (
            f"{i + 1:>2}  {entry.pod.name:<24}{format_bytes(entry.usage):>9}"
            f"{format_bytes(entry.request):>10}{_signed(entry.over):>10}"
        )
        pod, adj, score = kernel[i]
        right = f"{i + 1:>2}  {pod.name:<20}{qos_class(pod):<11}{adj:>5}{score:>8}"
        lines.append(left + "   " + right)
    lines += ["", "Inversions in the kubelet order:"]
    lines += _inversion_lines(kubelet_inv)
    lines += ["Inversions in the kernel order:"]
    lines += _inversion_lines(kernel_inv)
    return "\n".join(lines)


def _inversion_lines(inversions: Sequence[Inversion]) -> list[str]:
    if not inversions:
        return ["  none"]
    out = []
    for inv in inversions:
        behind = ", ".join(inv.ahead_of[:4]) + (" ..." if len(inv.ahead_of) > 4 else "")
        at = f" at t={inv.t}" if inv.t is not None else ""
        out.append(f"  {inv.pod} goes first{at}, ahead of {behind} (cause: {inv.cause})")
    return out


def render_replay(result: ReplayResult, inversions: Sequence[Inversion], limit: int | None) -> str:
    head = (
        f"{result.node}: {result.seconds} s replayed, peak pod working set "
        f"{format_bytes(result.peak_pod_ws)} at t={result.peak_t}, {len(result.events)} kill(s)"
    )
    lines = [head]
    shown = result.events if limit is None else result.events[:limit]
    lines += [f"  {event.line()}" for event in shown]
    if limit is not None and len(result.events) > limit:
        lines.append(f"  ... {len(result.events) - limit} more")
    if inversions:
        lines.append("  inversions:")
        lines += [f"  {line}" for line in _inversion_lines(inversions)]
    return "\n".join(lines)


def _first(result: ReplayResult) -> str:
    event = result.first
    if event is None:
        return "no kills"
    return f"{event.mechanism} kills {event.pod} at t={event.t}"


def _inv_summary(inversions: Sequence[Inversion]) -> str:
    if not inversions:
        return "none"
    return "; ".join(f"{i.pod} ({i.cause}, ahead of {len(i.ahead_of)})" for i in inversions)


def render_whatif(comparison: Comparison) -> str:
    before, after = comparison.before, comparison.after
    lines = [
        comparison.node,
        f"  before: {_first(before.result)}; {len(before.result.events)} kill(s); "
        f"inversions: {_inv_summary(before.inversions)}",
        f"  after:  {_first(after.result)}; {len(after.result.events)} kill(s); "
        f"inversions: {_inv_summary(after.inversions)}",
    ]
    detail = [c for c in comparison.changes if c.field != "priority"]
    priorities = len(comparison.changes) - len(detail)
    if detail or priorities:
        lines.append("  edits:")
        lines += [f"    {change.line()}" for change in detail[:6]]
        if len(detail) > 6:
            lines.append(f"    ... {len(detail) - 6} more")
        if priorities:
            lines.append(f"    priority classes assigned to {priorities} pods")
    if comparison.before.inversions:
        verdict = "VERIFIED" if comparison.verified else "NOT RESOLVED"
        lines.append(
            f"  {verdict}: inversion gone on replay for {', '.join(comparison.resolved) or 'none'}"
            + (
                f"; still present for {', '.join(comparison.unresolved)}"
                if comparison.unresolved
                else ""
            )
            + (
                f"; new inversions for {', '.join(comparison.introduced)}"
                if comparison.introduced
                else ""
            )
        )
    return "\n".join(lines)
