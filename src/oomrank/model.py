"""Pod, container and node specs, and loaders for YAML snapshots."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .units import format_quantity, parse_cpu, parse_duration, parse_memory

CRITICAL_PRIORITY = 2_000_000_000
"""Priority at which the kubelet treats a pod as critical (system-cluster/node-critical)."""


@dataclass(frozen=True)
class Container:
    """One container with its CPU (millicores) and memory (bytes) requests and limits.

    Zero quantities are dropped on load, as the API server's QoS computation ignores them.
    """

    name: str
    requests: Mapping[str, int] = field(default_factory=dict)
    limits: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Pod:
    name: str
    containers: tuple[Container, ...]
    init_containers: tuple[Container, ...] = ()
    tier: str = ""
    priority: int = 0
    priority_class: str = ""
    intended_qos: str | None = None
    usage: int | None = None
    p99: int | None = None

    @property
    def critical(self) -> bool:
        return self.priority >= CRITICAL_PRIORITY


@dataclass(frozen=True)
class Node:
    name: str
    capacity: int
    allocatable: int
    system_usage: int = 0
    eviction_hard: tuple[str, ...] = ()
    eviction_soft: tuple[str, ...] = ()
    eviction_soft_grace: Mapping[str, int] = field(default_factory=dict)
    housekeeping_interval: int = 10


def _resources(raw: Mapping[str, Any] | None) -> dict[str, int]:
    out: dict[str, int] = {}
    for key, value in (raw or {}).items():
        if key == "cpu":
            amount = parse_cpu(value)
        elif key == "memory":
            amount = parse_memory(value)
        else:
            continue
        if amount:
            out[key] = amount
    return out


def _require(raw: Mapping[str, Any], key: str, owner: str) -> Any:
    if key not in raw:
        raise ValueError(f"{owner} is missing required field {key!r}")
    return raw[key]


QOS_NAMES = ("Guaranteed", "Burstable", "BestEffort")


def container_from_dict(raw: Mapping[str, Any]) -> Container:
    resources = raw.get("resources") or {}
    return Container(
        name=str(_require(raw, "name", "container")),
        requests=_resources(resources.get("requests")),
        limits=_resources(resources.get("limits")),
    )


def pod_from_dict(raw: Mapping[str, Any]) -> Pod:
    containers = tuple(container_from_dict(c) for c in raw.get("containers", ()))
    if not containers:
        raise ValueError(f"pod {raw.get('name')!r} has no containers")
    name = str(_require(raw, "name", "pod"))
    intended = raw.get("intended_qos")
    if intended is not None and intended not in QOS_NAMES:
        raise ValueError(
            f"pod {name!r}: intended_qos must be one of {', '.join(QOS_NAMES)}, got {intended!r}"
        )
    return Pod(
        name=name,
        containers=containers,
        init_containers=tuple(container_from_dict(c) for c in raw.get("init_containers", ())),
        tier=str(raw.get("tier", "")),
        priority=int(raw.get("priority", 0)),
        priority_class=str(raw.get("priority_class", "")),
        intended_qos=intended,
        usage=parse_memory(raw["usage"]) if "usage" in raw else None,
        p99=parse_memory(raw["p99"]) if "p99" in raw else None,
    )


def _threshold_list(raw: Any) -> tuple[str, ...]:
    """Accept ``["memory.available<500Mi"]`` or the kubelet config form ``{signal: value}``."""
    if not raw:
        return ()
    if isinstance(raw, Mapping):
        return tuple(f"{signal}<{value}" for signal, value in raw.items())
    return tuple(str(item) for item in raw)


def node_from_dict(raw: Mapping[str, Any]) -> Node:
    grace = {str(k): parse_duration(v) for k, v in (raw.get("eviction_soft_grace") or {}).items()}
    name = str(_require(raw, "name", "node"))
    capacity = parse_memory(_require(raw, "capacity", f"node {name!r}"))
    return Node(
        name=name,
        capacity=capacity,
        allocatable=parse_memory(raw.get("allocatable", capacity)),
        system_usage=parse_memory(raw.get("system_usage", 0)),
        eviction_hard=_threshold_list(raw.get("eviction_hard")),
        eviction_soft=_threshold_list(raw.get("eviction_soft")),
        eviction_soft_grace=grace,
        housekeeping_interval=parse_duration(raw.get("housekeeping_interval", 10)),
    )


def _resource_to_dict(values: Mapping[str, int]) -> dict[str, str]:
    out: dict[str, str] = {}
    if "cpu" in values:
        cpu = values["cpu"]
        out["cpu"] = str(cpu // 1000) if cpu % 1000 == 0 else f"{cpu}m"
    if "memory" in values:
        out["memory"] = format_quantity(values["memory"])
    return out


def _container_to_dict(container: Container) -> dict[str, Any]:
    resources: dict[str, Any] = {}
    if container.requests:
        resources["requests"] = _resource_to_dict(container.requests)
    if container.limits:
        resources["limits"] = _resource_to_dict(container.limits)
    out: dict[str, Any] = {"name": container.name}
    if resources:
        out["resources"] = resources
    return out


def pod_to_dict(pod: Pod) -> dict[str, Any]:
    out: dict[str, Any] = {"name": pod.name}
    if pod.tier:
        out["tier"] = pod.tier
    if pod.priority:
        out["priority"] = pod.priority
    if pod.priority_class:
        out["priority_class"] = pod.priority_class
    if pod.intended_qos:
        out["intended_qos"] = pod.intended_qos
    out["containers"] = [_container_to_dict(c) for c in pod.containers]
    if pod.init_containers:
        out["init_containers"] = [_container_to_dict(c) for c in pod.init_containers]
    if pod.usage is not None:
        out["usage"] = format_quantity(pod.usage)
    if pod.p99 is not None:
        out["p99"] = format_quantity(pod.p99)
    return out


def node_to_dict(node: Node) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": node.name,
        "capacity": format_quantity(node.capacity),
        "allocatable": format_quantity(node.allocatable),
    }
    if node.system_usage:
        out["system_usage"] = format_quantity(node.system_usage)
    if node.eviction_hard:
        out["eviction_hard"] = list(node.eviction_hard)
    if node.eviction_soft:
        out["eviction_soft"] = list(node.eviction_soft)
    if node.eviction_soft_grace:
        out["eviction_soft_grace"] = {k: f"{v}s" for k, v in node.eviction_soft_grace.items()}
    out["housekeeping_interval"] = f"{node.housekeeping_interval}s"
    return out


def load_snapshot(path: str | Path) -> tuple[Node, list[Pod]]:
    """Load a node snapshot: ``node:`` plus ``pods:`` with optional ``usage`` and ``p99``."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, Mapping) or "node" not in data or "pods" not in data:
        raise ValueError(f"{path}: expected a mapping with 'node' and 'pods'")
    return node_from_dict(data["node"]), [pod_from_dict(p) for p in data["pods"]]
