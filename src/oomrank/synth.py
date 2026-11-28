"""Seeded generator for per-second working-set traces of a small cluster.

Four nodes of 16 GiB (allocatable 15 GiB, hard eviction at 500Mi) run about twelve pods each for
two hours. Three incidents are planted, one per node:

* node-2: ``transcode-7`` ramps at 20 MiB/s, slower than the 500Mi threshold band can absorb
  between two 10 s kubelet checks, so the kubelet gets to evict it.
* node-3: ``transcode-12`` jumps by 2 GiB/s, so pod memory reaches allocatable between two checks
  and the kernel OOM killer acts first.
* node-4: ``playback-api-3`` has no memory request, so a slow transcode wave ranks it first.

Node-1 is a quiet control. All arithmetic is integer, and every pod has its own seeded generator,
so a trace depends only on (seed, node, pod).
"""

from __future__ import annotations

import json
import random
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .model import Container, Node, Pod, node_from_dict, node_to_dict, pod_from_dict, pod_to_dict
from .units import GIB, MIB

DEFAULT_SECONDS = 7200
WANDER_PERIOD = 300

Keypoints = Sequence[tuple[int, int]]


@dataclass(frozen=True)
class NodeScenario:
    node: Node
    pods: tuple[Pod, ...]
    traces: dict[str, list[int]]


@dataclass(frozen=True)
class Planted:
    node: str
    kind: str
    pod: str
    t_start: int
    t_end: int
    description: str


@dataclass(frozen=True)
class Scenario:
    seed: int
    seconds: int
    nodes: tuple[NodeScenario, ...]
    planted: tuple[Planted, ...]

    def node(self, name: str) -> NodeScenario:
        for scenario in self.nodes:
            if scenario.node.name == name:
                return scenario
        raise KeyError(name)


def make_node(name: str) -> Node:
    return Node(
        name=name,
        capacity=16 * GIB,
        allocatable=15 * GIB,
        system_usage=512 * MIB,
        eviction_hard=("memory.available<500Mi",),
    )


def _container(name: str, requests: dict[str, int], limits: dict[str, int]) -> Container:
    return Container(name, requests, limits)


def api_pod(index: int, *, with_request: bool = True) -> Pod:
    """Playback API. Guaranteed at 1 GiB, or Burstable with no memory request."""
    if with_request:
        res = {"cpu": 1000, "memory": GIB}
        container = _container("api", dict(res), dict(res))
    else:
        container = _container("api", {"cpu": 500}, {})
    return Pod(f"playback-api-{index}", (container,), tier="api", intended_qos="Guaranteed")


def cache_pod(index: int) -> Pod:
    container = _container("cache", {"cpu": 250, "memory": 512 * MIB}, {})
    return Pod(f"session-cache-{index}", (container,), tier="cache")


def transcode_pod(index: int) -> Pod:
    container = _container("ffmpeg", {"cpu": 1000, "memory": 256 * MIB}, {})
    return Pod(f"transcode-{index}", (container,), tier="batch")


def shipper_pod(index: int) -> Pod:
    return Pod(f"log-shipper-{index}", (_container("shipper", {}, {}),), tier="agent")


def _levels(base: int, keypoints: Keypoints, seconds: int) -> list[int]:
    """Per-second level: ``base`` except along linear segments between consecutive keypoints."""
    levels = [base] * seconds
    for (t0, v0), (t1, v1) in zip(keypoints, keypoints[1:], strict=False):
        for t in range(max(t0, 0), min(t1, seconds - 1) + 1):
            levels[t] = v0 + (v1 - v0) * (t - t0) // (t1 - t0)
    return levels


def build_trace(
    seed: int,
    node: str,
    pod: str,
    seconds: int,
    base: int,
    noise_mib: int,
    wander_mib: int,
    keypoints: Keypoints = (),
) -> list[int]:
    """Working set per second: level + slow wander + per-second noise, floored at 1 MiB."""
    rng = random.Random(f"oomrank/{seed}/{node}/{pod}")
    anchors = [rng.randint(-wander_mib, wander_mib) for _ in range(seconds // WANDER_PERIOD + 2)]
    levels = _levels(base, keypoints, seconds)
    out: list[int] = []
    for t in range(seconds):
        i, r = divmod(t, WANDER_PERIOD)
        drift = anchors[i] + (anchors[i + 1] - anchors[i]) * r // WANDER_PERIOD
        out.append(max(MIB, levels[t] + (drift + rng.randint(-noise_mib, noise_mib)) * MIB))
    return out


# tier -> (noise MiB, wander MiB)
_JITTER = {"api": (12, 20), "cache": (12, 20), "batch": (8, 12), "agent": (2, 2)}


def _trace(
    seed: int, node: str, pod: Pod, seconds: int, base: int, kp: Keypoints = ()
) -> list[int]:
    noise, wander = _JITTER[pod.tier]
    return build_trace(seed, node, pod.name, seconds, base, noise, wander, kp)


def _ramp(t0: int, start: int, rate: int, peak: int, hold: int) -> list[tuple[int, int]]:
    """Linear ramp at ``rate`` bytes/s up to ``peak``, a hold, then an instant return to base."""
    t1 = t0 + -(-(peak - start) // rate)
    return [(t0, start), (t1, peak), (t1 + hold, peak), (t1 + hold + 1, start)]


def _spike(t0: int, start: int, steps: Sequence[int], hold: int) -> list[tuple[int, int]]:
    """Per-second jumps to the given levels, a hold at the last level, then back to base."""
    points = [(t0, start)] + [(t0 + i + 1, level) for i, level in enumerate(steps)]
    end = points[-1][0]
    return [*points, (end + hold, steps[-1]), (end + hold + 1, start)]


def _window(shapes: Sequence[Keypoints]) -> tuple[int, int]:
    """First second of the earliest shape to the last second of the latest hold, from keypoints."""
    return min(kp[0][0] for kp in shapes), max(kp[-2][0] for kp in shapes)


def generate(seed: int = 21, seconds: int = DEFAULT_SECONDS) -> Scenario:
    """Build the four-node scenario for a seed."""
    if seconds < 4000:
        raise ValueError("the planted incidents need at least 4000 seconds")
    layouts = {
        "node-1": ([api_pod(1), api_pod(2)], range(1, 5), range(1, 6), [shipper_pod(1)]),
        "node-2": ([api_pod(4), api_pod(5)], range(5, 9), range(6, 11), [shipper_pod(2)]),
        "node-3": ([api_pod(6), api_pod(7)], range(9, 13), range(11, 16), [shipper_pod(3)]),
        "node-4": (
            [api_pod(3, with_request=False), api_pod(8)],
            range(13, 17),
            range(16, 21),
            [shipper_pod(4)],
        ),
    }
    transcode_base = {"node-1": 600, "node-2": 1200, "node-3": 1700, "node-4": 400}
    nodes: list[NodeScenario] = []
    shaped: dict[tuple[str, str], Keypoints] = {}
    for name, (apis, caches, transcodes, shippers) in layouts.items():
        pods = [
            *apis,
            *(cache_pod(i) for i in caches),
            *(transcode_pod(i) for i in transcodes),
            *shippers,
        ]
        traces: dict[str, list[int]] = {}
        for pod in pods:
            base_mib = {"api": 850, "cache": 900, "agent": 64}.get(pod.tier, transcode_base[name])
            kp: Keypoints = ()
            if pod.name == "playback-api-3":
                base_mib = 1900
            elif pod.name == "transcode-3":  # node-1: a short, harmless spike
                kp = _ramp(5000, 600 * MIB, 500 * MIB, 2800 * MIB, 60)
            elif pod.name == "transcode-7":  # node-2: the slow ramp
                base_mib = 400
                kp = _ramp(2400, 400 * MIB, 20 * MIB, 5000 * MIB, 290)
            elif pod.name == "transcode-12":  # node-3: the fast spike
                base_mib = 400
                kp = _spike(3603, 400 * MIB, [400 * MIB + 2 * GIB, 4 * GIB], 60)
            elif name == "node-4" and pod.tier == "batch":  # node-4: a slow wave of transcodes
                stagger = (int(pod.name.rsplit("-", 1)[1]) % 5) * 10
                kp = _ramp(3000 + stagger, 400 * MIB, 2 * MIB, 1750 * MIB, 600)
            if kp:
                shaped[(name, pod.name)] = kp
            traces[pod.name] = _trace(seed, name, pod, seconds, base_mib * MIB, kp)
        nodes.append(NodeScenario(make_node(name), tuple(pods), traces))
    wave = [kp for (node, pod), kp in shaped.items() if node == "node-4"]
    planted = [
        Planted(
            "node-2",
            "slow-ramp",
            "transcode-7",
            *_window([shaped[("node-2", "transcode-7")]]),
            "20 MiB/s ramp, slower than the threshold band absorbs between kubelet checks",
        ),
        Planted(
            "node-3",
            "fast-spike",
            "transcode-12",
            *_window([shaped[("node-3", "transcode-12")]]),
            "2 GiB/s jump reaches allocatable before the next kubelet check",
        ),
        Planted(
            "node-4",
            "missing-request",
            "playback-api-3",
            *_window(wave),
            "Burstable API with no memory request ranks first for eviction",
        ),
    ]
    return Scenario(seed, seconds, tuple(nodes), tuple(planted))


def write_scenario(scenario: Scenario, directory: str | Path) -> list[Path]:
    """Write ``cluster.yaml`` and ``traces/<node>.json``; returns the files written."""
    root = Path(directory)
    (root / "traces").mkdir(parents=True, exist_ok=True)
    cluster: dict[str, Any] = {
        "seed": scenario.seed,
        "seconds": scenario.seconds,
        "nodes": [
            {**node_to_dict(n.node), "pods": [pod_to_dict(p) for p in n.pods]}
            for n in scenario.nodes
        ],
        "planted": [
            {
                "node": p.node,
                "kind": p.kind,
                "pod": p.pod,
                "t_start": p.t_start,
                "t_end": p.t_end,
                "description": p.description,
            }
            for p in scenario.planted
        ],
    }
    written = [root / "cluster.yaml"]
    written[0].write_text(yaml.safe_dump(cluster, sort_keys=False), encoding="utf-8")
    for n in scenario.nodes:
        path = root / "traces" / f"{n.node.name}.json"
        path.write_text(
            json.dumps({"pods": n.traces}, separators=(",", ":")) + "\n", encoding="utf-8"
        )
        written.append(path)
    return written


def load_scenario(directory: str | Path) -> Scenario:
    """Read what :func:`write_scenario` wrote."""
    root = Path(directory)
    cluster = yaml.safe_load((root / "cluster.yaml").read_text(encoding="utf-8"))
    nodes: list[NodeScenario] = []
    for raw in cluster["nodes"]:
        node = node_from_dict(raw)
        pods = tuple(pod_from_dict(p) for p in raw["pods"])
        data = json.loads((root / "traces" / f"{node.name}.json").read_text(encoding="utf-8"))
        nodes.append(NodeScenario(node, pods, {k: list(v) for k, v in data["pods"].items()}))
    planted = tuple(Planted(**p) for p in cluster.get("planted", ()))
    return Scenario(int(cluster["seed"]), int(cluster["seconds"]), tuple(nodes), planted)
