import json

from oomrank.qos import qos_class
from oomrank.synth import build_trace, generate, load_scenario, write_scenario
from oomrank.units import GIB, MIB


def test_shape_of_the_default_scenario(scenario):
    assert [n.node.name for n in scenario.nodes] == ["node-1", "node-2", "node-3", "node-4"]
    for n in scenario.nodes:
        assert n.node.capacity == 16 * GIB and n.node.allocatable == 15 * GIB
        assert n.node.eviction_hard == ("memory.available<500Mi",)
        assert len(n.pods) == 12
        assert all(len(series) == 7200 for series in n.traces.values())
        assert set(n.traces) == {p.name for p in n.pods}


def test_pod_classes_follow_the_brief(scenario):
    pods = {p.name: p for n in scenario.nodes for p in n.pods}
    assert qos_class(pods["playback-api-8"]) == "Guaranteed"
    assert pods["playback-api-8"].containers[0].requests["memory"] == GIB
    assert qos_class(pods["session-cache-1"]) == "Burstable"
    assert pods["session-cache-1"].containers[0].requests["memory"] == 512 * MIB
    assert pods["transcode-7"].containers[0].requests["memory"] == 256 * MIB
    assert qos_class(pods["log-shipper-1"]) == "BestEffort"
    api3 = pods["playback-api-3"]
    assert "memory" not in api3.containers[0].requests and qos_class(api3) == "Burstable"
    assert len(pods) == 48  # names are unique across the cluster


def test_planted_incidents_are_where_the_scenario_says(scenario):
    kinds = {(p.node, p.pod, p.kind) for p in scenario.planted}
    assert kinds == {
        ("node-2", "transcode-7", "slow-ramp"),
        ("node-3", "transcode-12", "fast-spike"),
        ("node-4", "playback-api-3", "missing-request"),
    }
    assert "transcode-7" in {p.name for p in scenario.node("node-2").pods}


def test_same_seed_gives_identical_traces_and_other_seeds_differ():
    first, second, other = generate(21), generate(21), generate(22)
    assert first == second
    assert first != other


def test_trace_depends_only_on_seed_node_and_pod():
    a = build_trace(1, "n", "p", 100, 500 * MIB, 8, 10)
    assert a == build_trace(1, "n", "p", 100, 500 * MIB, 8, 10)
    assert a != build_trace(1, "n", "q", 100, 500 * MIB, 8, 10)
    assert all(abs(v - 500 * MIB) <= 18 * MIB for v in a)


def test_ramp_rate_is_twenty_mib_per_second(scenario):
    series = scenario.node("node-2").traces["transcode-7"]
    gain = series[2500] - series[2400]
    assert abs(gain - 100 * 20 * MIB) <= 40 * MIB  # noise is a few MiB either side


def test_spike_rate_is_two_gib_per_second(scenario):
    series = scenario.node("node-3").traces["transcode-12"]
    assert series[3604] - series[3603] > int(1.9 * GIB)
    assert series[3602] < GIB


def test_roundtrip_through_disk(scenario, tmp_path):
    files = write_scenario(scenario, tmp_path)
    assert len(files) == 5
    loaded = load_scenario(tmp_path)
    assert loaded == scenario
    assert json.loads((tmp_path / "traces" / "node-1.json").read_text())["pods"]


def test_planted_windows_follow_the_traces(scenario):
    """The window opens where the shaped trace leaves base and closes after its last hold."""
    for window in scenario.planted:
        node = scenario.node(window.node)
        shaped = [
            node.traces[p.name]
            for p in node.pods
            if p.tier == "batch" and (window.node == "node-4" or p.name == window.pod)
        ]
        assert max(s[window.t_end] for s in shaped) > 1500 * MIB
        assert all(s[window.t_end + 1] < GIB for s in shaped)
        assert all(s[window.t_start - 1] < GIB for s in shaped)
