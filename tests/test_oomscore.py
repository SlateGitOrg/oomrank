import pytest

from oomrank.model import Container, Pod
from oomrank.oomscore import badness, container_oom_score_adj, pod_oom_score_adj
from oomrank.units import GIB, MIB

CAPACITY = 16 * GIB  # 17,179,869,184


def burstable(request: int | None) -> Pod:
    requests = {"cpu": 100}
    if request is not None:
        requests["memory"] = request
    return Pod("p", (Container("c", requests),))


@pytest.mark.parametrize(
    ("request_bytes", "expected"),
    [
        (4 * GIB, 750),  # 1000 - 1000*4Gi//16Gi
        (None, 999),  # 1000 would tie with BestEffort, so it is held at 999
        (16 * GIB, 3),  # 1000 - 1000 = 0, raised to the floor of 3
        (32 * GIB, 3),
        (1 * GIB, 938),  # 1000 - 62 (62.5 rounds down)
        (256 * MIB, 985),  # 1000 - 15
    ],
)
def test_burstable_adj(request_bytes, expected):
    pod = burstable(request_bytes)
    assert pod_oom_score_adj(pod, CAPACITY) == expected


def test_guaranteed_and_best_effort_adj():
    res = {"cpu": 1000, "memory": GIB}
    guaranteed = Pod("g", (Container("c", res, res),))
    best_effort = Pod("b", (Container("c"),))
    assert pod_oom_score_adj(guaranteed, CAPACITY) == -997
    assert pod_oom_score_adj(best_effort, CAPACITY) == 1000


def test_critical_priority_gets_guaranteed_adj_whatever_its_qos():
    pod = Pod("kube-proxy", (Container("c"),), priority=2_000_001_000)
    assert pod_oom_score_adj(pod, CAPACITY) == -997


def test_pod_adj_is_the_highest_container_adj():
    pod = Pod(
        "p",
        (Container("big", {"memory": 8 * GIB}), Container("small", {"memory": 1 * GIB})),
    )
    assert container_oom_score_adj(pod, pod.containers[0], CAPACITY) == 500
    assert container_oom_score_adj(pod, pod.containers[1], CAPACITY) == 938
    assert pod_oom_score_adj(pod, CAPACITY) == 938


def test_badness_is_per_mille_of_the_oom_domain_plus_adj():
    # 2 GiB of a 15 GiB domain is 133 per mille (133.3 rounded down).
    assert badness(2 * GIB, 938, 15 * GIB) == 133 + 938
    assert badness(0, -997, 15 * GIB) == -997
    assert badness(15 * GIB, 0, 15 * GIB) == 1000
