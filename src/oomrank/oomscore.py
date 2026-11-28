"""``oom_score_adj`` per container and the kernel's badness score, in per-mille form."""

from __future__ import annotations

from .model import Container, Pod
from .qos import BEST_EFFORT, GUARANTEED, effective_requests, qos_class

GUARANTEED_ADJ = -997
BEST_EFFORT_ADJ = 1000
MIN_BURSTABLE_ADJ = 1000 + GUARANTEED_ADJ  # 3: a Burstable pod never scores below this
MAX_BURSTABLE_ADJ = BEST_EFFORT_ADJ - 1  # 999: a Burstable pod never ties with BestEffort


def container_oom_score_adj(
    pod: Pod, container: Container, node_capacity: int, qos: str | None = None
) -> int:
    """The kubelet's QoS policy value for one container."""
    qos = qos or qos_class(pod)
    if pod.critical or qos == GUARANTEED:
        return GUARANTEED_ADJ
    if qos == BEST_EFFORT:
        return BEST_EFFORT_ADJ
    request = effective_requests(container).get("memory", 0)
    adj = 1000 - (1000 * request) // node_capacity
    return max(MIN_BURSTABLE_ADJ, min(MAX_BURSTABLE_ADJ, adj))


def pod_oom_score_adj(pod: Pod, node_capacity: int) -> int:
    """Pod-level adj: the highest container value, since the trace is per pod, not per process."""
    qos = qos_class(pod)
    return max(container_oom_score_adj(pod, c, node_capacity, qos) for c in pod.containers)


def badness(usage: int, oom_score_adj: int, domain_limit: int) -> int:
    """Kernel badness in per-mille: ``usage * 1000 // domain_limit + oom_score_adj``.

    The OOM domain is the pods cgroup, limited to node allocatable.
    """
    return usage * 1000 // domain_limit + oom_score_adj
