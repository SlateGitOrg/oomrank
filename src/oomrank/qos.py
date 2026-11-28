"""Pod QoS class, following the API server's ``GetPodQOS`` rules for cpu and memory."""

from __future__ import annotations

from .model import Container, Pod

GUARANTEED = "Guaranteed"
BURSTABLE = "Burstable"
BEST_EFFORT = "BestEffort"
_RESOURCES = ("cpu", "memory")


def effective_requests(container: Container) -> dict[str, int]:
    """Requests with the API-server default applied: an unset request equals the limit."""
    out = dict(container.requests)
    for resource, limit in container.limits.items():
        out.setdefault(resource, limit)
    return out


def qos_class(pod: Pod) -> str:
    """Classify a pod across its containers and init containers."""
    containers = (*pod.init_containers, *pod.containers)
    any_set = False
    guaranteed = True
    for container in containers:
        requests = effective_requests(container)
        if any(resource in requests or resource in container.limits for resource in _RESOURCES):
            any_set = True
        for resource in _RESOURCES:
            limit = container.limits.get(resource)
            if limit is None or requests.get(resource) != limit:
                guaranteed = False
    if not any_set:
        return BEST_EFFORT
    return GUARANTEED if guaranteed else BURSTABLE


def pod_memory_request(pod: Pod) -> int:
    """Scheduler-style effective memory request: max(sum of containers, largest init container)."""
    app = sum(effective_requests(c).get("memory", 0) for c in pod.containers)
    init = max((effective_requests(c).get("memory", 0) for c in pod.init_containers), default=0)
    return max(app, init)


def pod_memory_limit(pod: Pod) -> int | None:
    """Sum of container memory limits, or None when any container has no memory limit."""
    limits = [c.limits.get("memory") for c in pod.containers]
    if any(limit is None for limit in limits):
        return None
    return sum(limit for limit in limits if limit is not None)
