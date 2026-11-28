import pytest

from oomrank.model import Container, Node, Pod
from oomrank.oomscore import badness, pod_oom_score_adj
from oomrank.replay import CONTAINER_LIMIT, KERNEL, KUBELET, replay_node
from oomrank.units import MIB

NODE = Node(
    "n",
    capacity=1000 * MIB,
    allocatable=900 * MIB,
    eviction_hard=("memory.available<100Mi",),
)  # kubelet fires when pods exceed 800 MiB; the kernel when they reach 900 MiB


def pod(name, request=None, limit=None, priority=0):
    requests = {"memory": request * MIB} if request else {}
    limits = {"memory": limit * MIB} if limit else {}
    return Pod(name, (Container("c", requests, limits),), priority=priority)


def series(*pairs, n=60):
    """Piecewise-constant MiB series: pairs of (from_second, value)."""
    out = []
    for t in range(n):
        value = 0
        for start, v in pairs:
            if t >= start:
                value = v
        out.append(value * MIB)
    return out


def test_container_limit_kill():
    pods = [pod("capped", request=50, limit=100), pod("free")]
    traces = {"capped": series((0, 50), (7, 130)), "free": series((0, 100))}
    result = replay_node(NODE, pods, traces)
    assert [(e.t, e.pod, e.mechanism) for e in result.events] == [(7, "capped", CONTAINER_LIMIT)]
    assert result.events[0].node_after == 100 * MIB


def test_kernel_kills_between_checks_with_the_highest_badness():
    pods = [pod("a", request=500), pod("b", request=100), pod("c")]
    traces = {
        "a": series((0, 200), (5, 350)),
        "b": series((0, 200), (5, 300)),
        "c": series((0, 200), (5, 250)),
    }
    result = replay_node(NODE, pods, traces)
    first = result.events[0]
    assert (first.t, first.mechanism) == (5, KERNEL)  # 900 MiB total at t=5; next tick is t=10
    scores = {
        p.name: badness(traces[p.name][5], pod_oom_score_adj(p, NODE.capacity), NODE.allocatable)
        for p in pods
    }
    assert first.pod == max(scores, key=scores.get) == "c"  # BestEffort, adj 1000
    assert first.badness == scores["c"]


def test_kubelet_acts_on_the_next_tick_not_when_the_threshold_is_crossed():
    pods = [pod("x", request=100), pod("y", request=100)]
    traces = {"x": series((0, 300), (12, 450)), "y": series((0, 300), (12, 400))}  # 850 MiB at t=12
    result = replay_node(NODE, pods, traces)
    event = result.events[0]
    assert (event.t, event.mechanism, event.pod) == (20, KUBELET, "x")  # crossed at 12, tick at 20
    assert (event.rank, event.rank_of) == (1, 2)


def test_at_most_one_kubelet_eviction_per_interval():
    # 50 pods of 17 MiB: 850 MiB, then 833, 816 after each eviction, and 799 clears the threshold.
    pods = [pod(f"p{i:02d}", request=10) for i in range(50)]
    traces = {p.name: series((0, 17), n=100) for p in pods}
    result = replay_node(NODE, pods, traces)
    assert [(e.t, e.mechanism) for e in result.events] == [
        (0, KUBELET),
        (10, KUBELET),
        (20, KUBELET),
    ]
    assert [e.node_after for e in result.events] == [833 * MIB, 816 * MIB, 799 * MIB]


def test_every_kill_is_unique_and_the_node_drops_by_exactly_the_victims_working_set():
    pods = [pod(f"p{i}", request=10) for i in range(8)]
    traces = {p.name: series((0, 105), (30, 120), (40, 140), n=100) for p in pods}
    result = replay_node(NODE, pods, traces)
    assert len(result.events) >= 3
    names = [e.pod for e in result.events]
    assert len(names) == len(set(names))
    for event in result.events:
        assert event.node_before - event.node_after == event.usage


def test_each_event_names_its_mechanism_and_reason():
    pods = [pod("capped", request=50, limit=100), pod("big", request=50)]
    traces = {"capped": series((0, 60), (3, 150)), "big": series((0, 100), (30, 920))}
    result = replay_node(NODE, pods, traces)
    assert [e.mechanism for e in result.events] == [CONTAINER_LIMIT, KERNEL]
    assert "memory limit" in result.events[0].reason
    assert "allocatable" in result.events[1].reason


def test_critical_pod_survives_kubelet_eviction():
    pods = [pod("dns", priority=2_000_000_000), pod("web", request=10)]
    traces = {"dns": series((0, 500)), "web": series((0, 320))}
    result = replay_node(NODE, pods, traces)
    assert [(e.t, e.pod) for e in result.events] == [(0, "web")]


def test_missing_trace_is_an_error():
    with pytest.raises(ValueError, match="no trace"):
        replay_node(NODE, [pod("a")], {})


def test_quiet_node_has_no_events_and_reports_its_peak():
    result = replay_node(NODE, [pod("a")], {"a": series((0, 100), (10, 300))})
    assert result.events == ()
    assert (result.peak_pod_ws, result.peak_t) == (300 * MIB, 10)
