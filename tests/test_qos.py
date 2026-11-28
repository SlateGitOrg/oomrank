import pytest
import yaml

from helpers import FIXTURES, pods_from_yaml
from oomrank.model import Container, Pod
from oomrank.qos import effective_requests, pod_memory_limit, pod_memory_request, qos_class

EXPECTED = {
    p["name"]: p["expect"]
    for p in yaml.safe_load((FIXTURES / "qos_pods.yaml").read_text(encoding="utf-8"))["pods"]
}
PODS = pods_from_yaml("qos_pods.yaml")


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_fixture_pod_class(name):
    assert qos_class(PODS[name]) == EXPECTED[name]


def test_six_fixture_pods():
    assert len(PODS) == 6


def test_request_defaults_to_limit():
    container = PODS["guaranteed-defaulted"].containers[0]
    assert effective_requests(container) == {"cpu": 1000, "memory": 1024**3}


def test_init_container_breaks_guaranteed():
    pod = PODS["init-breaks-guaranteed"]
    assert qos_class(Pod(pod.name, pod.containers)) == "Guaranteed"
    assert qos_class(pod) == "Burstable"


def test_zero_quantities_are_ignored():
    from oomrank.model import container_from_dict

    container = container_from_dict({"name": "c", "resources": {"requests": {"memory": "0"}}})
    assert container.requests == {}
    assert qos_class(Pod("p", (container,))) == "BestEffort"


def test_pod_memory_request_is_max_of_sum_and_largest_init():
    app = Container("a", {"memory": 100}), Container("b", {"memory": 50})
    init = (Container("i", {"memory": 400}),)
    assert pod_memory_request(Pod("p", app)) == 150
    assert pod_memory_request(Pod("p", app, init)) == 400


def test_pod_memory_limit_needs_every_container_limited():
    both = (Container("a", limits={"memory": 100}), Container("b", limits={"memory": 50}))
    one = (Container("a", limits={"memory": 100}), Container("b"))
    assert pod_memory_limit(Pod("p", both)) == 150
    assert pod_memory_limit(Pod("p", one)) is None
