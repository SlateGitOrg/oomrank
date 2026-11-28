"""Command line: ``oomrank rank | replay | whatif | synth``."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

import yaml

from .inversions import replay_inversions
from .model import load_snapshot
from .replay import replay_node
from .report import rank_to_dict, render_rank, render_replay, render_whatif
from .synth import DEFAULT_SECONDS, Scenario, generate, load_scenario, write_scenario
from .units import parse_memory
from .whatif import Edits, compare, p99


def _add_source(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--seed", type=int, help="generate the scenario in memory (default 21)")
    parser.add_argument(
        "--seconds", type=int, help=f"scenario length (default {DEFAULT_SECONDS}), not with --dir"
    )
    parser.add_argument(
        "--dir", type=Path, help="read a scenario written by `oomrank synth` (not with --seed)"
    )
    parser.add_argument("--node", help="only this node")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="oomrank", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    rank = sub.add_parser("rank", help="kubelet eviction order and kernel OOM order of a snapshot")
    rank.add_argument("snapshot", type=Path)
    rank.add_argument("--json", action="store_true")

    synth = sub.add_parser("synth", help="write a seeded scenario (default: .tmp/synth)")
    synth.add_argument("--seed", type=int, default=21)
    synth.add_argument("--seconds", type=int, default=DEFAULT_SECONDS)
    synth.add_argument("--out", type=Path, default=Path(".tmp/synth"))

    replay = sub.add_parser("replay", help="replay working-set traces and list every kill")
    _add_source(replay)
    replay.add_argument("--limit", type=int, help="events shown per node")
    replay.add_argument("--json", action="store_true")

    whatif = sub.add_parser("whatif", help="apply spec edits and replay the same traces")
    _add_source(whatif)
    whatif.add_argument("--batch-limit", default="3Gi", help="memory limit added to batch pods")
    whatif.add_argument("--no-requests", action="store_true")
    whatif.add_argument("--no-priorities", action="store_true")
    whatif.add_argument("--no-limits", action="store_true")
    return parser


def _scenario(args: argparse.Namespace) -> Scenario:
    if args.dir:
        if args.seed is not None or args.seconds is not None:
            raise ValueError(
                "--seed and --seconds generate a scenario; they cannot be used with --dir"
            )
        return load_scenario(args.dir)
    seed = 21 if args.seed is None else args.seed
    return generate(seed, DEFAULT_SECONDS if args.seconds is None else args.seconds)


def _selected(scenario: Scenario, node: str | None):
    nodes = [n for n in scenario.nodes if node is None or n.node.name == node]
    if not nodes:
        raise ValueError(f"no node named {node!r}")
    return nodes


def _rank(args: argparse.Namespace) -> int:
    node, pods = load_snapshot(args.snapshot)
    print(json.dumps(rank_to_dict(node, pods), indent=2) if args.json else render_rank(node, pods))
    return 0


def _synth(args: argparse.Namespace) -> int:
    scenario = generate(args.seed, args.seconds)
    files = write_scenario(scenario, args.out)
    pod_count = sum(len(n.pods) for n in scenario.nodes)
    print(
        f"seed {scenario.seed}: {len(scenario.nodes)} nodes, {pod_count} pods, {scenario.seconds} s"
    )
    for planted in scenario.planted:
        window = f"t={planted.t_start}-{planted.t_end}"
        print(f"planted {planted.kind}: {planted.node} {planted.pod} {window}")
    print(f"wrote {len(files)} files to {args.out}")
    return 0


def _replay(args: argparse.Namespace) -> int:
    scenario = _scenario(args)
    blocks = []
    dumped = []
    for n in _selected(scenario, args.node):
        result = replay_node(n.node, n.pods, n.traces)
        p99s = {name: p99(series) for name, series in n.traces.items()}
        inversions = replay_inversions(result.events, {p.name: p for p in n.pods}, p99s)
        blocks.append(render_replay(result, inversions, args.limit))
        dumped.append(
            {
                "node": n.node.name,
                "events": [e.to_dict() for e in result.events],
                "inversions": [i.to_dict() for i in inversions],
            }
        )
    print(json.dumps(dumped, indent=2) if args.json else "\n".join(blocks))
    return 0


def _whatif(args: argparse.Namespace) -> int:
    scenario = _scenario(args)
    edits = Edits(
        requests=not args.no_requests,
        priorities=not args.no_priorities,
        limits=not args.no_limits,
        batch_limit=parse_memory(args.batch_limit),
    )
    for n in _selected(scenario, args.node):
        print(render_whatif(compare(n.node, n.pods, n.traces, edits)))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handlers = {"rank": _rank, "synth": _synth, "replay": _replay, "whatif": _whatif}
    try:
        return handlers[args.command](args)
    except (ValueError, OSError, yaml.YAMLError) as error:
        print(f"oomrank: error: {error}", file=sys.stderr)
        return 2
    except KeyError as error:
        print(f"oomrank: error: missing required field {error.args[0]!r}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
