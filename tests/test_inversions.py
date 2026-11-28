from oomrank.inversions import (
    ABOVE_REQUEST,
    BEST_EFFORT_POD,
    MISSING_REQUEST,
    REQUEST_BELOW_P99,
    cause_of,
    more_important,
    rank_inversions,
    replay_inversions,
)
from oomrank.kubelet import rank_for_eviction
from oomrank.model import Container, Pod
from oomrank.replay import KUBELET, Event
from oomrank.units import MIB


def pod(name, request=None, priority=0, intended=None, p99=None, limit=None):
    requests = {"memory": request * MIB} if request else {}
    limits = {"memory": limit * MIB} if limit else {}
    return Pod(
        name,
        (Container("c", requests, limits),),
        priority=priority,
        intended_qos=intended,
        p99=p99 * MIB if p99 else None,
    )


def test_importance_is_priority_then_intended_guaranteed():
    api = pod("api", intended="Guaranteed")
    batch = pod("batch")
    assert more_important(api, batch)
    assert not more_important(batch, api)
    assert more_important(pod("hi", priority=10), api)
    assert not more_important(batch, pod("other"))


def test_causes():
    assert cause_of(pod("be")) == BEST_EFFORT_POD
    assert cause_of(Pod("nr", (Container("c", {"cpu": 100}),))) == MISSING_REQUEST
    assert cause_of(pod("low", request=100, p99=900)) == REQUEST_BELOW_P99
    assert cause_of(pod("ok", request=100, p99=150)) == ABOVE_REQUEST
    assert cause_of(pod("hint", request=100), usage_hint=500 * MIB) == REQUEST_BELOW_P99


def test_rank_inversion_lists_the_less_important_pods_behind():
    api = Pod("api", (Container("c", {"cpu": 100}),), intended_qos="Guaranteed")
    batch = [pod("b1", request=100), pod("b2", request=100)]
    usage = {"api": 900 * MIB, "b1": 300 * MIB, "b2": 200 * MIB}
    ranked = rank_for_eviction([api, *batch], usage)
    found = rank_inversions(ranked, "n")
    assert [(i.pod, i.ahead_of, i.cause) for i in found] == [("api", ("b1", "b2"), MISSING_REQUEST)]


def test_no_inversion_when_the_important_pod_is_ranked_last():
    api = pod("api", request=1000, intended="Guaranteed")
    batch = pod("b", request=100)
    ranked = rank_for_eviction([api, batch], {"api": 800 * MIB, "b": 300 * MIB})
    assert rank_inversions(ranked) == []


def test_replay_inversion_ignores_container_limit_kills_and_dead_pods():
    api = pod("api", intended="Guaranteed", limit=100)
    b1, b2 = pod("b1", request=10), pod("b2", request=10)
    pods = {p.name: p for p in (api, b1, b2)}

    def event(t, name, mechanism):
        return Event(t, "n", name, mechanism, "r", 1, 0, 3, 2)

    own_limit = [event(1, "api", "container-limit")]
    assert replay_inversions(own_limit, pods) == []
    # b1 dies first, so when api is evicted only b2 is still alive behind it.
    events = [event(1, "b1", KUBELET), event(2, "api", KUBELET)]
    found = replay_inversions(events, pods)
    assert [(i.pod, i.ahead_of, i.t) for i in found] == [("api", ("b2",), 2)]


def test_intended_qos_typo_is_rejected():
    import pytest

    from oomrank.model import pod_from_dict

    raw = {"name": "a", "containers": [{"name": "c"}], "intended_qos": "guaranteed"}
    with pytest.raises(ValueError, match="intended_qos must be one of"):
        pod_from_dict(raw)
    assert pod_from_dict({**raw, "intended_qos": "Guaranteed"}).intended_qos == "Guaranteed"
