from oomrank.model import Container, Pod
from oomrank.units import GIB, MIB
from oomrank.whatif import Edits, apply_edits, p99


def test_p99_is_nearest_rank():
    assert p99(list(range(1, 101))) == 99
    assert p99([5]) == 5
    assert p99(list(range(200, 0, -1))) == 198


def make_pods():
    guaranteed = Pod(
        "api-g",
        (Container("c", {"cpu": 1000, "memory": GIB}, {"cpu": 1000, "memory": GIB}),),
        tier="api",
    )
    no_request = Pod("api-n", (Container("c", {"cpu": 500}),), tier="api")
    batch = Pod("tc", (Container("c", {"memory": 256 * MIB}),), tier="batch")
    capped = Pod("tc2", (Container("c", {"memory": 256 * MIB}, {"memory": 2 * GIB}),), tier="batch")
    return [guaranteed, no_request, batch, capped]


TRACES = {
    "api-g": [800 * MIB] * 100,
    "api-n": [1000 * MIB + i * 1000 for i in range(100)],
    "tc": [300 * MIB] * 100,
    "tc2": [300 * MIB] * 100,
}


def test_request_is_p99_rounded_up_to_a_mib_and_only_where_it_is_missing_or_lower():
    edited, changes = apply_edits(make_pods(), TRACES, Edits(priorities=False, limits=False))
    by_name = {p.name: p for p in edited}
    expected = -(-(1000 * MIB + 98 * 1000) // MIB) * MIB  # p99 is index 98 of 100 samples
    assert by_name["api-n"].containers[0].requests["memory"] == expected == 1001 * MIB
    assert by_name["api-g"].containers[0].requests["memory"] == GIB  # already above p99
    assert [c.pod for c in changes] == ["api-n"]


def test_limits_only_go_on_batch_pods_without_one():
    edited, changes = apply_edits(make_pods(), TRACES, Edits(requests=False, priorities=False))
    by_name = {p.name: p for p in edited}
    assert by_name["tc"].containers[0].limits["memory"] == 3 * GIB
    assert by_name["tc2"].containers[0].limits["memory"] == 2 * GIB
    assert "memory" not in by_name["api-n"].containers[0].limits
    assert [c.pod for c in changes] == ["tc"]


def test_priority_classes_are_assigned_by_tier():
    edited, _ = apply_edits(make_pods(), TRACES, Edits(requests=False, limits=False))
    by_name = {p.name: p for p in edited}
    assert by_name["api-n"].priority == 1_000_000
    assert by_name["api-n"].priority_class == "playback-critical"
    assert by_name["tc"].priority == 0


def test_edits_do_not_mutate_the_input_pods():
    pods = make_pods()
    apply_edits(pods, TRACES, Edits())
    assert pods[1].containers[0].requests == {"cpu": 500}
    assert pods[1].priority == 0


def test_new_inversions_stop_a_recommendation_from_verifying():
    from oomrank.inversions import Inversion
    from oomrank.whatif import Comparison, Outcome

    old = Inversion("api-n", ("tc",), "missing-request")
    new = Inversion("cache-1", ("tc",), "usage-above-request")
    fixed = Comparison("n", Outcome(None, (old,)), Outcome(None, ()), ())
    assert fixed.verified and fixed.introduced == ()
    worse = Comparison("n", Outcome(None, (old,)), Outcome(None, (new,)), ())
    assert worse.resolved == ("api-n",) and worse.unresolved == ()
    assert worse.introduced == ("cache-1",) and not worse.verified
