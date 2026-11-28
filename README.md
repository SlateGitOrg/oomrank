# oomrank

[![CI](https://github.com/SlateGitOrg/oomrank/actions/workflows/ci.yml/badge.svg)](https://github.com/SlateGitOrg/oomrank/actions/workflows/ci.yml)

![oomrank](assets/hero.png)

oomrank predicts which pods die first when a Kubernetes node runs out of memory. It reproduces the
kubelet's QoS classification, its `oom_score_adj` policy and its node-pressure eviction ranking, adds
the kernel OOM killer's badness score, and replays per-second working-set traces through all three
kill paths (container limit, kubelet eviction, kernel OOM). It flags pods that are killed or ranked
ahead of less important ones, and re-runs the same trace with spec edits to check that a
recommendation really removes the inversion without adding new ones. The traces in this repository are synthetic.

## The problem

Media companies pack ffmpeg transcoding jobs onto the same nodes as their playback APIs to use spare
memory. When a transcode spikes, the API pods are sometimes the ones killed. The kubelet ranks pods
by usage above request, so an API with no memory request looks like the worst offender, and a fast
spike lets the kernel OOM killer act before the kubelet's next eviction check. Engineers usually
learn the kill order from incidents rather than from the pod specs.

## How it works

```mermaid
flowchart TD
    A[Pod specs<br/>requests, limits, priority] --> C[QoS class and<br/>oom_score_adj]
    B[Recorded working sets<br/>one value per second] --> D[Per-second replay]
    C --> D
    A --> E[Kubelet ranking<br/>over request, priority, overage]
    E --> D
    D --> F[Container-limit OOMKill]
    D --> G[Kubelet eviction<br/>10 s check ticks]
    D --> H[Kernel OOM<br/>highest badness]
    F --> I[Event log]
    G --> I
    H --> I
    I --> J[Inversion report]
    J --> K[What-if: edit specs,<br/>replay the same traces]
    K --> L[Before and after comparison]
```

Each second the replay does three things in order. First, any pod above its own memory limit is
killed (container-limit). Second, while total pod working set is at or above node allocatable, the
kernel kills the pod with the highest badness, `usage * 1000 // allocatable + oom_score_adj`; this
happens immediately. Third, on housekeeping ticks (every 10 s by default) the kubelet evaluates its
thresholds and evicts at most one pod, the first in its ranking that is not critical. Every event
records which mechanism fired and why.

The rules, as implemented:

* QoS (`oomrank.qos`): requests default to limits; Guaranteed needs cpu and memory requests equal
  to limits in every container, init containers included; BestEffort has no cpu or memory request or
  limit at all; everything else is Burstable.
* `oom_score_adj` (`oomrank.oomscore`): Guaranteed and node-critical pods get -997, BestEffort 1000,
  Burstable `1000 - 1000 * memoryRequest // nodeCapacity` clamped to [3, 999].
* Eviction (`oomrank.kubelet`): thresholds such as `memory.available<500Mi` or `<5%` (decimal percents like `2.5%` work), hard or soft
  with a grace period, evaluated against `memory.available` (capacity minus node working set) and
  `allocatableMemory.available` (allocatable minus pod working set). Pods are ranked by whether usage
  exceeds the request, then lower priority first, then larger usage minus request.
* Inversions (`oomrank.inversions`): a pod is more important than another if its priority is higher,
  or the priorities are equal and only it is marked `intended_qos: Guaranteed` (`intended_qos` must be `Guaranteed`, `Burstable` or `BestEffort`; anything else is an error). The cause is a missing
  request, BestEffort, a request under half of p99 usage, or plain usage above request.

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# Rank the pods of one node snapshot (kubelet order and kernel order)
.venv/bin/oomrank rank tests/fixtures/node4.yaml

# The same two orders and inversions as JSON
.venv/bin/oomrank rank tests/fixtures/node4.yaml --json

# Replay the seeded 4-node, 2-hour scenario and list every kill
.venv/bin/oomrank replay --seed 21

# Apply spec edits, replay the same traces, and check the inversion is gone
.venv/bin/oomrank whatif --seed 21 --node node-4

# Write the scenario (cluster.yaml and one trace file per node) to .tmp/synth
.venv/bin/oomrank synth --seed 21
.venv/bin/oomrank replay --dir .tmp/synth
```

Python 3.12 or newer. The only runtime dependency is PyYAML.

A node snapshot is a YAML file with a `node` (`capacity`, `allocatable`, `system_usage`,
`eviction_hard`, optional `eviction_soft` with `eviction_soft_grace`) and a list of `pods`
(`containers` with `resources`, optional `init_containers`, `priority`, `intended_qos`, and for
`rank` the current working set as `usage`, optionally `p99`). Quantities accept the Kubernetes
forms, including exponents such as `129e6`. See `tests/fixtures/`. `--seed` and `--seconds`
generate a scenario and are rejected together with `--dir`.

## Example output

`oomrank rank tests/fixtures/node4.yaml`, a snapshot of node-4 under pressure:

```text
node-4  capacity 16.0GiB  allocatable 15.0GiB  pod working set 14.8GiB

 #  KUBELET EVICTION ORDER      usage   request      over    #  KERNEL OOM ORDER    qos          adj badness
 1  playback-api-3             1.9GiB        0B   +1.9GiB    1  playback-api-3      Burstable    999    1122
 2  transcode-16               1.7GiB  256.0MiB   +1.4GiB    2  transcode-16        Burstable    985    1098
 3  transcode-17               1.7GiB  256.0MiB   +1.4GiB    3  transcode-17        Burstable    985    1098
 4  transcode-18               1.7GiB  256.0MiB   +1.4GiB    4  transcode-18        Burstable    985    1098
 5  transcode-19               1.7GiB  256.0MiB   +1.4GiB    5  transcode-19        Burstable    985    1098
 6  transcode-20               1.7GiB  256.0MiB   +1.4GiB    6  transcode-20        Burstable    985    1098
 7  session-cache-13         900.0MiB  512.0MiB +388.0MiB    7  session-cache-13    Burstable    969    1027
 8  session-cache-14         900.0MiB  512.0MiB +388.0MiB    8  session-cache-14    Burstable    969    1027
 9  session-cache-15         900.0MiB  512.0MiB +388.0MiB    9  session-cache-15    Burstable    969    1027
10  session-cache-16         900.0MiB  512.0MiB +388.0MiB   10  session-cache-16    Burstable    969    1027
11  log-shipper-4             64.0MiB        0B  +64.0MiB   11  log-shipper-4       BestEffort  1000    1004
12  playback-api-8           850.0MiB    1.0GiB -174.0MiB   12  playback-api-8      Guaranteed  -997    -942

Inversions in the kubelet order:
  playback-api-3 goes first, ahead of transcode-16, transcode-17, transcode-18, transcode-19 ... (cause: missing-request)
Inversions in the kernel order:
  playback-api-3 goes first, ahead of transcode-16, transcode-17, transcode-18, transcode-19 ... (cause: missing-request)
```

`oomrank replay --seed 21`. The data is synthetic: four 16 GiB nodes (15 GiB allocatable, hard
eviction at 500Mi), 12 pods each, with one planted incident per node:

```text
node-1: 7200 s replayed, peak pod working set 10.4GiB at t=5009, 0 kill(s)
node-2: 7200 s replayed, peak pod working set 14.6GiB at t=2617, 1 kill(s)
  t=02620 node-2 kubelet         transcode-7      ws=4.7GiB rank=1/12  hard threshold memory.available<500Mi met: allocatableMemory.available 443.0MiB < 500.0MiB
node-3: 7200 s replayed, peak pod working set 15.9GiB at t=3605, 1 kill(s)
  t=03605 node-3 kernel          transcode-12     ws=4.0GiB adj=985 badness=1252  pod working set 15.9GiB reached allocatable 15.0GiB between kubelet checks
node-4: 7200 s replayed, peak pod working set 14.6GiB at t=3670, 1 kill(s)
  t=03670 node-4 kubelet         playback-api-3   ws=1.9GiB rank=1/12  hard threshold memory.available<500Mi met: allocatableMemory.available 429.0MiB < 500.0MiB
  inversions:
    playback-api-3 goes first at t=3670, ahead of log-shipper-4, session-cache-13, session-cache-14, session-cache-15 ... (cause: missing-request)
```

`oomrank whatif --seed 21 --node node-4`:

```text
node-4
  before: kubelet kills playback-api-3 at t=3670; 1 kill(s); inversions: playback-api-3 (missing-request, ahead of 10)
  after:  kubelet kills transcode-20 at t=3670; 1 kill(s); inversions: none
  edits:
    playback-api-3: memory request none -> 1.9GiB (p99)
    transcode-16: memory limit none -> 3.0GiB
    transcode-17: memory limit none -> 3.0GiB
    transcode-18: memory limit none -> 3.0GiB
    transcode-19: memory limit none -> 3.0GiB
    transcode-20: memory limit none -> 3.0GiB
    priority classes assigned to 6 pods
  VERIFIED: inversion gone on replay for playback-api-3
```

Node-2 shows the slow ramp: 20 MiB/s adds 200 MiB per 10 s check, less than the 500Mi band, so the
kubelet sees the pressure first and evicts the transcode worker. Node-3 shows the fast spike: the pod
working set goes from 12.3 GiB to 15.9 GiB in two seconds, so the kernel acts between checks.
Node-4 shows the missing request: `playback-api-3` has `oom_score_adj` 999 and counts as using
1.9GiB above a request of zero, so it outranks every transcode worker.

## Design decisions

* **Replay seconds, not events.** The traces are one value per pod per second, so the replay is a
  plain loop over seconds. This makes the check-tick timing (a pod can cross a threshold at t=12 and
  be evicted at t=20) a visible property of the output instead of something that has to be argued.
  The cost is that the replay is only as accurate as the sampling interval.
* **Kill paths stay separate.** Container-limit, kernel and kubelet kills are different code paths
  with different inputs (limit, badness, ranking), and every event carries its mechanism. A
  recommendation is verified against the replay rather than by reasoning about the rules.
* **Pod-level traces, pod-level adj.** Working sets are recorded per pod, so a pod's
  `oom_score_adj` is the highest of its containers' values and the container-limit check uses the sum
  of container limits (only when every container has one). Per-container traces would need cgroup
  data that most clusters do not export.
* **Killed pods stay dead.** A container that hits its limit is restarted by the kubelet in a real
  cluster, and an evicted pod is rescheduled elsewhere. The replay stops at the first kill of each
  pod, because the question is the kill order, not the restart behaviour.
* **No memcg notifications.** The kubelet can also react to cgroup memory events between ticks
  (`--kernel-memcg-notification`), which is off by default. oomrank models the default: thresholds are
  only evaluated on housekeeping ticks.
* **The 500Mi band also guards allocatable memory.** A `memory.available<500Mi` threshold is applied
  to `allocatableMemory.available` as well as to `memory.available`, with the same 500Mi band. A stock
  kubelet evaluates the allocatable signal against `<0`, so this is a modelling choice made so that
  one threshold covers both signals; the node-2 and node-4 evictions above fire on the allocatable
  signal because of it.
* **Importance needs intent.** Priority alone cannot say that an API was meant to outrank a batch
  job when both have priority 0, so pods can carry `intended_qos: Guaranteed`. Inversions are defined
  against that, not against the QoS class the spec accidentally ended up with.

## Testing

```bash
.venv/bin/python -m pytest -q
```

109 tests: hand-computed values for QoS, `oom_score_adj` (4 GiB request gives 750, no request 999,
request at or above capacity 3), threshold parsing (`5%` of 17,179,869,184 is 858,993,459), the
ranking on a five-pod fixture, replay behaviour on small hand-built traces, and the planted
incidents of `oomrank synth --seed 21` (including the invariants: planted windows that match the trace keypoints, no pod killed twice,
node usage drops by exactly the victim's working set, identical output for identical seed). CI runs ruff and
pytest on Python 3.12 and 3.13.

## Project layout

```text
src/oomrank/
  units.py        quantity, percentage and duration parsing, byte formatting
  model.py        Pod, Container, Node and YAML loaders
  qos.py          QoS class, effective requests, pod memory request and limit
  oomscore.py     oom_score_adj and kernel badness
  kubelet.py      thresholds, eviction signals, eviction ranking
  replay.py       per-second replay with the three kill paths
  inversions.py   priority inversions in a ranking or a replay
  whatif.py       spec edits and the before/after replay
  synth.py        seeded scenario generator and on-disk format
  report.py       plain-text rendering
  cli.py          rank, replay, whatif, synth
tests/            unit tests, scenario tests and fixtures (node snapshots only)
.github/workflows/ci.yml
```

## License

MIT. See `LICENSE`.
