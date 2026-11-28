"""The planted incidents of ``oomrank synth --seed 21``, recovered by the replay."""

import pytest

from oomrank.inversions import MISSING_REQUEST, replay_inversions
from oomrank.oomscore import badness, pod_oom_score_adj
from oomrank.replay import CONTAINER_LIMIT, KERNEL, KUBELET, replay_node
from oomrank.whatif import Edits, compare, p99


@pytest.fixture(scope="module")
def results(scenario):
    return {n.node.name: replay_node(n.node, n.pods, n.traces) for n in scenario.nodes}


def test_quiet_node_has_no_kills(results):
    assert results["node-1"].events == ()


def test_node2_first_event_is_a_kubelet_eviction_of_transcode_7_on_a_tick(scenario, results):
    event = results["node-2"].events[0]
    window = next(p for p in scenario.planted if p.node == "node-2")
    assert (event.mechanism, event.pod) == (KUBELET, "transcode-7")
    assert event.t % 10 == 0
    assert window.t_start <= event.t <= window.t_end
    assert event.rank == 1
    assert len(results["node-2"].events) == 1


def test_node2_ramp_is_too_slow_for_the_kernel_to_get_there_first(scenario, results):
    assert results["node-2"].peak_pod_ws < scenario.node("node-2").node.allocatable


def test_node3_kernel_kill_precedes_any_kubelet_eviction_and_takes_the_highest_badness(
    scenario, results
):
    events = results["node-3"].events
    assert events[0].mechanism == KERNEL
    n3 = scenario.node("node-3")
    t = events[0].t
    assert t % 10 != 0
    scores = {
        p.name: badness(n3.traces[p.name][t], pod_oom_score_adj(p, n3.node.capacity), 15 * 1024**3)
        for p in n3.pods
    }
    assert events[0].badness == max(scores.values())
    assert events[0].pod == max(scores, key=lambda name: (scores[name], name))
    assert events[0].pod == "transcode-12"


def test_node3_kubelet_never_saw_the_pressure(scenario, results):
    n3 = scenario.node("node-3")
    kill = results["node-3"].events[0].t
    for t in range(0, kill, 10):
        total = sum(series[t] for series in n3.traces.values())
        assert total < n3.node.allocatable - 500 * 1024**2


def test_node4_reports_the_playback_api_inversion(scenario, results):
    n4 = scenario.node("node-4")
    event = results["node-4"].events[0]
    assert (event.mechanism, event.pod, event.rank) == (KUBELET, "playback-api-3", 1)
    p99s = {name: p99(series) for name, series in n4.traces.items()}
    found = replay_inversions(results["node-4"].events, {p.name: p for p in n4.pods}, p99s)
    assert [(i.pod, i.cause) for i in found] == [("playback-api-3", MISSING_REQUEST)]
    assert "transcode-16" in found[0].ahead_of


def test_node4_whatif_removes_the_inversion_and_a_transcode_worker_goes_first(scenario):
    n4 = scenario.node("node-4")
    comparison = compare(n4.node, n4.pods, n4.traces, Edits())
    assert comparison.verified
    assert comparison.resolved == ("playback-api-3",)
    assert comparison.after.inversions == ()
    first = comparison.after.result.events[0]
    assert first.pod.startswith("transcode-")
    request = next(c for c in comparison.changes if c.field == "memory request")
    assert request.pod == "playback-api-3"


def test_node4_requests_alone_are_enough(scenario):
    n4 = scenario.node("node-4")
    edits = Edits(priorities=False, limits=False)
    comparison = compare(n4.node, n4.pods, n4.traces, edits)
    assert comparison.verified
    assert comparison.after.result.events[0].pod.startswith("transcode-")


def test_without_edits_nothing_is_resolved(scenario):
    n4 = scenario.node("node-4")
    edits = Edits(requests=False, priorities=False, limits=False)
    comparison = compare(n4.node, n4.pods, n4.traces, edits)
    assert not comparison.verified
    assert comparison.unresolved == ("playback-api-3",)
    assert comparison.after.result.events == comparison.before.result.events


def test_batch_limit_turns_the_kernel_kill_into_a_container_limit_kill(scenario):
    n3 = scenario.node("node-3")
    comparison = compare(n3.node, n3.pods, n3.traces, Edits())
    first = comparison.after.result.events[0]
    assert (first.mechanism, first.pod) == (CONTAINER_LIMIT, "transcode-12")
    assert len(comparison.after.result.events) == 1


def test_replay_invariants_hold_on_every_node(scenario, results):
    for name, result in results.items():
        pods = [e.pod for e in result.events]
        assert len(pods) == len(set(pods)), name
        for event in result.events:
            assert event.node_before - event.node_after == event.usage


def test_replay_is_identical_for_identical_seed(scenario, results):
    from oomrank.synth import generate

    again = generate(21)
    for n in again.nodes:
        repeat = replay_node(n.node, n.pods, n.traces)
        assert [e.to_dict() for e in repeat.events] == [
            e.to_dict() for e in results[n.node.name].events
        ]
