import pytest
import yaml

from helpers import FIXTURES, pods_from_yaml
from oomrank.kubelet import (
    ALLOCATABLE_AVAILABLE,
    MEMORY_AVAILABLE,
    EvictionManager,
    parse_threshold,
    pick_eviction_victim,
    rank_for_eviction,
)
from oomrank.model import Container, Node, Pod, node_from_dict
from oomrank.units import GIB, MIB


def make_node(**kw) -> Node:
    base = dict(
        name="n",
        capacity=16 * GIB,
        allocatable=15 * GIB,
        system_usage=512 * MIB,
        eviction_hard=("memory.available<500Mi",),
    )
    return Node(**{**base, **kw})


def test_threshold_percent_of_capacity():
    threshold = parse_threshold("memory.available<5%")
    assert threshold.limit(17_179_869_184) == 858_993_459


def test_threshold_absolute():
    assert parse_threshold("memory.available<100Mi").limit(17_179_869_184) == 104_857_600


@pytest.mark.parametrize(
    "bad", ["memory.available>5%", "disk.available<10%", "memory.available<", "memory.available<0%"]
)
def test_threshold_rejects_bad_input(bad):
    with pytest.raises(ValueError):
        parse_threshold(bad)


def test_node_accepts_kubelet_config_mapping_form():
    node = node_from_dict(
        {"name": "n", "capacity": "16Gi", "eviction_hard": {"memory.available": "500Mi"}}
    )
    assert node.eviction_hard == ("memory.available<500Mi",)


def test_signals():
    signals = EvictionManager(make_node()).signals(14 * GIB)
    assert signals[MEMORY_AVAILABLE] == 16 * GIB - 14 * GIB - 512 * MIB  # 1.5 GiB
    assert signals[ALLOCATABLE_AVAILABLE] == GIB


def test_hard_threshold_fires_on_the_allocatable_signal_first():
    manager = EvictionManager(make_node())
    assert manager.check(0, 14 * GIB + 400 * MIB) is None  # 624 MiB of allocatable left
    trigger = manager.check(10, 14 * GIB + 600 * MIB)  # 424 MiB left
    assert trigger is not None
    assert trigger.signal == ALLOCATABLE_AVAILABLE
    assert trigger.kind == "hard"
    assert trigger.limit == 500 * MIB


def test_percent_threshold_uses_each_signals_own_capacity():
    manager = EvictionManager(make_node(eviction_hard=("memory.available<10%",)))
    # 13.7 GiB of pods leaves 1.32 GiB of allocatable (limit 10% of 15 GiB) and 1.8 GiB of node
    # memory.available (limit 10% of 16 GiB), so only the allocatable signal fires.
    trigger = manager.check(0, 13 * GIB + 700 * MIB)
    assert trigger is not None
    assert (trigger.signal, trigger.limit) == (ALLOCATABLE_AVAILABLE, 15 * GIB // 10)
    # Heavy system usage (2.5 GiB) makes memory.available fire while allocatable is still fine.
    node = make_node(eviction_hard=("memory.available<10%",), system_usage=int(2.5 * GIB))
    trigger = EvictionManager(node).check(0, 13 * GIB)
    assert trigger is not None
    assert (trigger.signal, trigger.limit) == (MEMORY_AVAILABLE, 16 * GIB * 10 // 100)


def test_soft_threshold_waits_for_its_grace_period_and_resets():
    node = make_node(
        eviction_hard=(),
        eviction_soft=("memory.available<2Gi",),
        eviction_soft_grace={"memory.available": 30},
    )
    manager = EvictionManager(node)
    over = 13 * GIB + 800 * MIB
    assert [manager.check(t, over) is None for t in (0, 10, 20)] == [True, True, True]
    trigger = manager.check(30, over)
    assert trigger is not None and trigger.kind == "soft"
    assert manager.check(40, 8 * GIB) is None  # recovered: the clock restarts
    assert manager.check(50, over) is None
    assert manager.check(70, over) is None
    assert manager.check(80, over) is not None


def test_soft_threshold_without_grace_is_rejected():
    node = make_node(eviction_soft=("memory.available<2Gi",))
    with pytest.raises(ValueError, match="grace"):
        EvictionManager(node)


def test_ranking_matches_the_hand_written_order():
    data = yaml.safe_load((FIXTURES / "rank5.yaml").read_text(encoding="utf-8"))
    pods = pods_from_yaml("rank5.yaml")
    usage = {name: pod.usage for name, pod in pods.items()}
    ranked = rank_for_eviction(pods.values(), usage)
    assert [r.pod.name for r in ranked] == data["expect_order"]
    assert [r.exceeds for r in ranked] == [True, True, True, False, False]


def test_ranking_ties_break_by_name():
    pods = [Pod(n, (Container("c", {"memory": 100}),)) for n in ("b", "a", "c")]
    ranked = rank_for_eviction(pods, {"a": 200, "b": 200, "c": 200})
    assert [r.pod.name for r in ranked] == ["a", "b", "c"]


def test_critical_pods_are_ranked_but_never_picked():
    critical = Pod("dns", (Container("c"),), priority=2_000_000_000)
    other = Pod("web", (Container("c", {"memory": 10}),))
    ranked = rank_for_eviction([critical, other], {"dns": 500, "web": 5})
    assert ranked[0].pod.name == "dns"
    position, entry = pick_eviction_victim(ranked)
    assert (position, entry.pod.name) == (2, "web")
    assert pick_eviction_victim(ranked[:1]) is None


def test_threshold_percent_may_be_decimal():
    threshold = parse_threshold("memory.available<2.5%")
    assert threshold.limit(16 * 1024**3) == 16 * 1024**3 * 25 // 1000
    assert parse_threshold("memory.available<100%").limit(1000) == 1000


@pytest.mark.parametrize("bad", ["memory.available<1.2.3%", "memory.available<101%"])
def test_threshold_percent_errors_are_readable(bad):
    with pytest.raises(ValueError, match="percentage"):
        parse_threshold(bad)
