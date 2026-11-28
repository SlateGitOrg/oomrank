import json

import pytest

from helpers import FIXTURES, squash
from oomrank.cli import main


def run(capsys, *argv):
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, squash(captured.out), squash(captured.err), captured.out


def test_rank_prints_both_orders_side_by_side(capsys):
    code, out, _, raw = run(capsys, "rank", str(FIXTURES / "node4.yaml"))
    assert code == 0
    assert "KUBELET EVICTION ORDER" in out and "KERNEL OOM ORDER" in out
    row = next(line for line in raw.splitlines() if line.lstrip().startswith("1 "))
    assert "playback-api-3" in row and "999" in row and "1122" in row
    assert "playback-api-3 goes first, ahead of transcode-16" in out
    assert "(cause: missing-request)" in out


def test_rank_json(capsys):
    code, _, _, raw = run(capsys, "rank", str(FIXTURES / "node4.yaml"), "--json")
    assert code == 0
    data = json.loads(raw)
    assert data["node"] == "node-4"
    first = data["kubelet_order"][0]
    assert first["rank"] == 1 and first["pod"] == "playback-api-3"
    assert data["kernel_order"][0]["oom_score_adj"] == 999
    assert data["kernel_order"][0]["badness"] == 1122
    assert len(data["kubelet_order"]) == len(data["kernel_order"])
    assert data["kubelet_inversions"][0]["pod"] == "playback-api-3"
    assert data["kubelet_inversions"][0]["cause"] == "missing-request"


def test_rank_flags_best_effort_below_burstable_in_the_kernel_order(capsys):
    _, _, _, raw = run(capsys, "rank", str(FIXTURES / "node4.yaml"))
    rows = [line for line in raw.splitlines() if "log-shipper-4" in line]
    assert "BestEffort" in rows[0] and "1000" in rows[0] and "1004" in rows[0]


def test_rank_without_usage_is_a_clean_error(capsys, tmp_path):
    path = tmp_path / "n.yaml"
    path.write_text(
        "node: {name: n, capacity: 1Gi}\npods:\n  - {name: a, containers: [{name: c}]}\n"
    )
    code, out, err, _ = run(capsys, "rank", str(path))
    assert code == 2 and out == "" and "without usage" in err


def test_rank_missing_file(capsys):
    code, _, err, _ = run(capsys, "rank", "no-such.yaml")
    assert code == 2 and "oomrank: error" in err


def test_synth_writes_files(capsys, tmp_path):
    code, out, _, _ = run(
        capsys, "synth", "--seed", "21", "--seconds", "4200", "--out", str(tmp_path)
    )
    assert code == 0
    assert "4 nodes, 48 pods, 4200 s" in out and "wrote 5 files" in out
    assert (tmp_path / "cluster.yaml").exists()
    assert (tmp_path / "traces" / "node-4.json").exists()


def test_replay_from_a_written_scenario_matches_the_in_memory_one(capsys, tmp_path):
    run(capsys, "synth", "--seed", "21", "--out", str(tmp_path))
    _, from_disk, _, _ = run(capsys, "replay", "--dir", str(tmp_path), "--node", "node-2")
    _, in_memory, _, _ = run(capsys, "replay", "--seed", "21", "--node", "node-2")
    assert from_disk == in_memory
    assert "kubelet transcode-7" in in_memory


def test_replay_json(capsys):
    code, _, _, raw = run(capsys, "replay", "--node", "node-3", "--json")
    assert code == 0
    data = json.loads(raw)
    assert data[0]["node"] == "node-3"
    assert data[0]["events"][0]["mechanism"] == "kernel"


def test_replay_limit_elides_events(capsys):
    _, out, _, _ = run(capsys, "replay", "--node", "node-3", "--limit", "0")
    assert "... 1 more" in out


def test_replay_unknown_node(capsys):
    code, _, err, _ = run(capsys, "replay", "--node", "node-9")
    assert code == 2 and "node-9" in err


def test_whatif_reports_the_verified_inversion(capsys):
    code, out, _, _ = run(capsys, "whatif", "--node", "node-4")
    assert code == 0
    assert "before: kubelet kills playback-api-3 at t=3670" in out
    assert "after: kubelet kills transcode-" in out
    assert "VERIFIED: inversion gone on replay for playback-api-3" in out


def test_whatif_flags_switch_edits_off(capsys):
    _, out, _, _ = run(
        capsys, "whatif", "--node", "node-4", "--no-requests", "--no-priorities", "--no-limits"
    )
    assert "NOT RESOLVED" in out


def test_requires_a_command():
    with pytest.raises(SystemExit):
        main([])


def test_missing_required_field_is_named(capsys, tmp_path):
    path = tmp_path / "n.yaml"
    path.write_text("node: {name: n}\npods: []\n")
    code, _, err, _ = run(capsys, "rank", str(path))
    assert code == 2 and "node 'n' is missing required field 'capacity'" in err


def test_malformed_yaml_is_a_clean_error(capsys, tmp_path):
    path = tmp_path / "n.yaml"
    path.write_text("node: [unclosed\n")
    code, out, err, _ = run(capsys, "rank", str(path))
    assert code == 2 and out == "" and "oomrank: error" in err and "Traceback" not in err


def test_seed_with_dir_is_rejected(capsys, tmp_path):
    code, _, err, _ = run(capsys, "replay", "--dir", str(tmp_path), "--seed", "3")
    assert code == 2 and "cannot be used with --dir" in err
