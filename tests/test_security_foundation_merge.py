"""The sharded security-foundation lane proves exactly what one strict run proves.

Shard selection and evidence (``tests/pg_races.py``) and the merge
(``tests/security_foundation_merge.py``) run here on synthetic projects and synthetic evidence; no
PostgreSQL is needed. CI runs the real thing: four shards, then the merge job.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests import pg_races as foundation
from tests import security_foundation_merge as merge_module
from tests.test_pg_races import GOOD_GROUPS, strict_run

ROOT = Path(__file__).resolve().parents[1]
BROKER_NODE = "tests/test_parser_runner.py::test_broker_reservation_admission_evidence"
SELECTION = foundation.STRICT_SELECTION

TESTS = "".join(
    f"@pytest.mark.{'pg_race' if i % 2 else 'foundation_redis'}\ndef test_t{i}(): pass\n"
    for i in range(7)
)
BODY = GOOD_GROUPS + TESTS


def shard_run(tmp_path, k, n, *, body=BODY, **kwargs):
    out = tmp_path / f"shard-{k}-{n}.json"
    result = strict_run(
        tmp_path,
        body,
        args=(f"--security-shard={k}/{n}", f"--security-evidence-out={out}"),
        **kwargs,
    )
    return result, (json.loads(out.read_text()) if out.exists() else None)


def test_shard_assignment_is_a_deterministic_partition(tmp_path):
    n = 3
    runs = [shard_run(tmp_path, k, n) for k in range(1, n + 1)]
    assert all(result.returncode == 0 for result, _ in runs), runs[0][0].stdout
    docs = [doc for _, doc in runs]
    nodes = [doc["shard_nodes"] for doc in docs]
    union = sorted(node for shard in nodes for node in shard)
    assert len(union) == len(set(union)) == 9, "disjoint shards"
    full = sorted(
        f"test_synthetic.py::{name}"
        for name in ["test_race", "test_redis", *(f"test_t{i}" for i in range(7))]
    )
    assert union == full, "the union is the whole selection"
    assert {doc["full_digest"] for doc in docs} == {foundation.selection_digest(full)}
    assert all(doc["full_count"] == 9 and doc["total"] == n for doc in docs)
    # Round-robin over the collected order (definition order here): item i goes to shard i % N + 1.
    order = ["test_race", "test_redis", *(f"test_t{i}" for i in range(7))]
    for k, shard in enumerate(nodes):
        assert shard == sorted(f"test_synthetic.py::{name}" for name in order[k::n])
    # Deterministic: a second run of shard 2 selects the same nodes.
    again = shard_run(tmp_path, 2, n)[1]
    assert again["shard_nodes"] == nodes[1]


def test_one_shard_of_one_equals_the_unsharded_run(tmp_path):
    unsharded = strict_run(tmp_path, BODY)
    result, doc = shard_run(tmp_path, 1, 1)
    assert unsharded.returncode == result.returncode == 0
    assert len(doc["shard_nodes"]) == doc["full_count"] == 9
    assert doc["bad"] == []


def test_a_shard_holding_no_required_node_or_group_still_passes(tmp_path):
    # Shard 2 of 9 holds one test: whole-selection checks (required nodes, both groups) are the
    # merge's job in shard mode. Unsharded they still fail (test_pg_races.py).
    result, doc = shard_run(tmp_path, 2, 9)
    assert result.returncode == 0, result.stdout + result.stderr
    assert doc["shard_nodes"] == ["test_synthetic.py::test_redis"]
    assert doc["migration_calls"] == []


def test_a_shard_with_a_nonpass_fails_and_records_it(tmp_path):
    result, doc = shard_run(
        tmp_path, 2, 2, body=BODY + "@pytest.mark.pg_race\ndef test_bad(): assert False\n"
    )
    assert result.returncode == 1, result.stdout
    assert "test_synthetic.py::test_bad" in doc["bad"]


@pytest.mark.parametrize(
    "args",
    [
        ("--security-shard=1/2",),
        ("--security-evidence-out=x.json",),
        ("--security-shard=0/2", "--security-evidence-out=x.json"),
        ("--security-shard=3/2", "--security-evidence-out=x.json"),
        ("--security-shard=a/b", "--security-evidence-out=x.json"),
    ],
)
def test_shard_options_are_validated(tmp_path, args):
    assert strict_run(tmp_path, BODY, args=args).returncode == 4


def test_shard_options_need_the_strict_flag(tmp_path):
    # Without --require-security-foundation the options must not silently do nothing.
    result = subprocess.run(  # noqa: S603 -- fixed pytest command over one repository test file
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "--collect-only",
            "tests/test_security_foundation_merge.py",
            "--security-shard=1/2",
            f"--security-evidence-out={tmp_path / 'x.json'}",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        check=False,
    )
    assert result.returncode == 4
    assert "needs --require-security-foundation" in result.stdout + result.stderr


# ---- the merge, over synthetic evidence ------------------------------------------------------

NODES = [f"t.py::test_{i}" for i in range(8)]
REQUIRED = NODES[0]


def doc_for(k, n, nodes=NODES, **change):
    mine = nodes[k - 1 :: n]
    doc = {
        "format": 1,
        "shard": k,
        "total": n,
        "selection": SELECTION,
        "keyword": "",
        "require_parser_runtime": True,
        "full_digest": foundation.selection_digest(nodes),
        "full_count": len(nodes),
        "shard_nodes": sorted(mine),
        "selected": sorted(mine),
        "bad": [],
        "migration_calls": sorted(set(mine) & {REQUIRED}),
        "optional_prerequisites": {},
        "counts": {},
        "groups": {
            "pg_race": sorted(node for node in mine if nodes.index(node) % 2),
            "foundation_redis": sorted(node for node in mine if not nodes.index(node) % 2),
        },
        "evidence": {
            "observations": {},
            "phases": {node: ["call", "setup", "teardown"] for node in mine},
            "bad": [],
            "violations": [],
        },
        "parser_runtime": {"selected": [nodes[1]] if nodes[1] in mine else [], "nonpasses": []},
    }
    doc.update(change)
    return doc


@pytest.fixture
def lane(tmp_path, monkeypatch, capsys):
    """A 3-shard synthetic lane. ``run(docs, deselect=())`` returns (exit status, stderr, stdout)."""
    monkeypatch.setattr(merge_module, "collect_selection", lambda selection: list(NODES))
    monkeypatch.setattr(foundation, "REQUIRED_MIGRATION_NODES", frozenset({REQUIRED}))
    monkeypatch.setattr(foundation, "REQUIRED_REPLAY_NODES", frozenset())
    monkeypatch.setattr(foundation, "_required_file_regressions", lambda: ())
    monkeypatch.setattr(
        foundation,
        "_policy_inputs",
        lambda: (foundation.PolicyInputs("api", (), {}, {}, {}, {}),),
    )

    def run(docs, deselect=()):
        paths = []
        for index, doc in enumerate(docs):
            path = tmp_path / f"evidence-{index}.json"
            path.write_text(doc if isinstance(doc, str) else json.dumps(doc))
            paths.append(str(path))
        capsys.readouterr()
        status = merge_module.merge(paths, deselect)
        out = capsys.readouterr()
        return status, out.err, out.out

    return run


def good(n=3):
    return [doc_for(k, n) for k in range(1, n + 1)]


def test_merge_accepts_a_complete_set(lane):
    status, err, out = lane(good())
    assert (status, err) == (0, "")
    assert "pg_race=4, foundation_redis=4" in out and "parser_runtime=1" in out


def test_merge_refuses_a_missing_shard(lane):
    status, err, _ = lane(good()[:2])
    assert status == 1
    assert "missing-shard: 3/3" in err and "shard-file-count: expected 3, got 2" in err
    assert "node-in-no-shard: t.py::test_2" in err


def test_merge_refuses_a_duplicated_shard(lane):
    docs = good()
    docs[2] = docs[1]
    status, err, _ = lane(docs)
    assert status == 1
    assert "duplicate-shard: 2/3" in err and "missing-shard: 3/3" in err
    assert "node-in-two-shards: t.py::test_1" in err


def test_merge_refuses_a_digest_mismatch(lane):
    docs = good()
    docs[1]["full_digest"] = foundation.selection_digest(NODES[:-1])
    status, err, _ = lane(docs)
    assert status == 1 and "digest-mismatch: shard 2" in err


def test_merge_refuses_nodes_in_no_shard_and_two_shards_and_unknown_nodes(lane):
    docs = good()
    docs[0]["shard_nodes"].remove("t.py::test_0")
    docs[1]["shard_nodes"].append("t.py::test_3")  # also in shard 1 (3 % 3 == 0)
    docs[2]["shard_nodes"].append("t.py::test_ghost")
    status, err, _ = lane(docs)
    assert status == 1
    assert "node-in-no-shard: t.py::test_0" in err
    assert "node-in-two-shards: t.py::test_3" in err
    assert "node-not-selected: t.py::test_ghost" in err


def test_merge_refuses_a_different_selection_or_a_keyword_filter(lane):
    docs = good()
    docs[0]["selection"] = "pg_race"
    docs[1]["keyword"] = "not slow"
    docs[2]["require_parser_runtime"] = False
    status, err, _ = lane(docs)
    assert status == 1
    assert "selection-mismatch: shard 1" in err and "-k 'not slow'" in err
    assert "parser-runtime-not-required: shard 3" in err


def test_merge_refuses_any_bad_shard(lane):
    docs = good()
    docs[1]["bad"] = ["t.py::test_1"]
    status, err, _ = lane(docs)
    assert status == 1 and "shard-bad: shard 2: t.py::test_1" in err


def test_merge_refuses_a_shard_that_did_not_run_its_tests(lane):
    docs = good()
    del docs[0]["evidence"]["phases"]["t.py::test_3"]
    docs[1]["evidence"]["phases"]["t.py::test_4"] = ["setup", "teardown"]
    status, err, _ = lane(docs)
    assert status == 1
    assert "incomplete-run: t.py::test_3" in err and "incomplete-run: t.py::test_4" in err


def test_merge_allows_only_a_recorded_optional_setup_skip(lane):
    docs = good()
    docs[1]["evidence"]["phases"]["t.py::test_4"] = ["setup", "teardown"]
    docs[1]["optional_prerequisites"] = {"t.py::test_4": "restore runtime absent"}
    status, err, out = lane(docs)
    assert (status, err) == (0, "")
    assert "Optional owner acceptance skipped: t.py::test_4: restore runtime absent" in out


def test_merge_refuses_a_missing_migration_call(lane):
    docs = good()
    docs[0]["migration_calls"] = []
    status, err, _ = lane(docs)
    assert status == 1 and "missing-required-node-call: t.py::test_0" in err


def test_merge_refuses_a_missing_required_node(lane, monkeypatch):
    monkeypatch.setattr(foundation, "REQUIRED_MIGRATION_NODES", frozenset({"t.py::test_absent"}))
    status, err, _ = lane(good())
    assert status == 1 and "missing-required-node: t.py::test_absent" in err


def test_merge_refuses_an_empty_marker_group(lane):
    docs = good()
    for doc in docs:
        doc["groups"]["foundation_redis"] = []
    status, err, _ = lane(docs)
    assert status == 1 and "empty-group: no selected test in foundation_redis" in err


def test_merge_refuses_an_empty_parser_runtime_and_a_runtime_nonpass(lane):
    docs = good()
    for doc in docs:
        doc["parser_runtime"]["selected"] = []
    status, err, _ = lane(docs)
    assert status == 1 and "empty-parser-runtime" in err
    docs = good()
    docs[1]["parser_runtime"]["nonpasses"] = ["t.py::test_1"]
    status, err, _ = lane(docs)
    assert status == 1 and "parser-runtime-nonpass: t.py::test_1" in err


def test_merge_refuses_an_unreviewed_observer_site(lane):
    docs = good()
    docs[2]["evidence"]["violations"] = ["app.somewhere.new_site"]
    status, err, _ = lane(docs)
    assert status == 1 and "unreviewed_admission_observer: app.somewhere.new_site" in err


def test_merge_refuses_missing_file_regression_evidence(lane, monkeypatch):
    monkeypatch.setattr(foundation, "_required_file_regressions", lambda: ("t.py::test_5",))
    docs = good()
    docs[2]["evidence"]["bad"] = ["t.py::test_5"]
    status, err, _ = lane(docs)
    assert status == 1 and "missing-regression-evidence: t.py::test_5" in err


def test_merge_refuses_unreadable_evidence(lane):
    status, err, _ = lane(["{not json", *good()[1:]])
    assert status == 1 and "unreadable-evidence: evidence-0.json" in err
    broken = good()
    del broken[0]["groups"]
    status, err, _ = lane(broken)
    assert status == 1 and "unreadable-evidence" in err


def test_merge_refuses_a_deselect_of_an_unselected_node(lane):
    status, err, _ = lane(good(), deselect=["t.py::typo"])
    assert status == 1 and "deselect-not-selected: t.py::typo" in err


def test_merge_deselect_drops_that_nodes_evidence(lane):
    # A real deselection removes a required node from the selection, which a single strict run
    # refuses at collection ("requires every migration proof node").
    status, err, _ = lane(good(), deselect=[REQUIRED])
    assert status == 1 and "missing-required-node: t.py::test_0" in err
    # Deselecting an ordinary node is accepted: the rest of the evidence still holds.
    status, err, _ = lane(good(), deselect=["t.py::test_5"])
    assert (status, err) == (0, "")


def broker_inputs():
    from parser_runner.main import create_app
    from scripts.generate_route_policy import inventory_app
    from scripts.parser_runner_policy import policy_inputs
    from tests.parser_runner_helpers import InventoryRefusalRuntime

    policies, budgets = policy_inputs()
    return (
        foundation.PolicyInputs("api", (), {}, {}, {}, {}),
        foundation.PolicyInputs(
            "parser-runner",
            inventory_app(create_app(runtime=InventoryRefusalRuntime())),
            policies,
            budgets,
            {},
            {},
        ),
    )


async def real_broker_evidence(monkeypatch):
    """The admission rows the REAL broker reservation test records, as a shard writes them."""
    from types import SimpleNamespace

    from tests.route_policy_evidence import AdmissionEvidence, regression_node
    from tests.test_parser_runner import test_broker_reservation_admission_evidence

    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    token = regression_node.set(BROKER_NODE)
    try:
        await test_broker_reservation_admission_evidence()
    finally:
        regression_node.reset(token)
    for phase in ("setup", "call", "teardown"):
        evidence.report(SimpleNamespace(nodeid=BROKER_NODE, passed=True, when=phase))
    return {
        "observations": {
            node: sorted([s, limiter, op.method, op.path] for s, limiter, op in rows)
            for node, rows in evidence.observations.items()
        },
        "phases": {node: sorted(phases) for node, phases in evidence.phases.items()},
        "bad": [],
        "violations": [],
    }


async def test_merge_broker_negative_over_real_broker_evidence(lane, monkeypatch):
    """The sharded form of test_full_strict_command_requires_broker_evidence."""
    broker = await real_broker_evidence(monkeypatch)
    nodes = [*NODES, BROKER_NODE]
    docs = [doc_for(k, 3, nodes) for k in range(1, 4)]
    owner = next(doc for doc in docs if BROKER_NODE in doc["shard_nodes"])
    owner["evidence"] = {
        **owner["evidence"],
        "observations": broker["observations"],
        "phases": {**owner["evidence"]["phases"], **broker["phases"]},
    }
    monkeypatch.setattr(merge_module, "collect_selection", lambda selection: list(nodes))
    monkeypatch.setattr(foundation, "_policy_inputs", broker_inputs)
    # Other broker nodes' evidence is not in this synthetic set, so the merge reports their
    # operations; the reservation node, whose real evidence is present, is not mentioned ...
    status, err, _ = lane(docs)
    assert BROKER_NODE not in err, err
    # ... and without that node's evidence the merge names it, as the nested full run did.
    status, err, _ = lane(docs, deselect=[BROKER_NODE])
    assert status == 1
    lines = [line for line in err.splitlines() if BROKER_NODE in line]
    assert lines and all("parser-runner: missing_admission_observation" in line for line in lines)
    assert any("POST /parser/v1/reservations" in line for line in lines), err


# ---- the real lane's negative: run by the merge job over the downloaded shard evidence ---------


def test_real_shard_evidence_requires_broker_evidence():
    """CI merge job: dropping the broker node's evidence from the REAL shards must be refused.

    Replaces the nested full strict run (``test_full_strict_command_requires_broker_evidence``,
    90-110 minutes) in the sharded lane. It reads the merge job's shard files from
    ``DM_SHARD_EVIDENCE_DIR`` and asserts what that nested run asserted.
    """
    directory = os.environ.get("DM_SHARD_EVIDENCE_DIR")
    if not directory:
        pytest.skip("requires the downloaded shard evidence (DM_SHARD_EVIDENCE_DIR)")
    files = sorted(str(path) for path in Path(directory).glob("*.json"))
    assert files, "no shard evidence in " + directory
    result = subprocess.run(  # noqa: S603 -- fixed interpreter and module, reviewed arguments
        [
            sys.executable,
            "-m",
            "tests.security_foundation_merge",
            "--deselect",
            BROKER_NODE,
            *files,
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        timeout=1800,
        check=False,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    failures = [
        line
        for line in result.stderr.splitlines()
        if not line.startswith("Security foundation refuses")
    ]
    assert failures, output
    assert all(
        line.startswith("parser-runner: missing_admission_observation") for line in failures
    ), output
    assert "POST /parser/v1/reservations" in result.stderr and BROKER_NODE in result.stderr, output
    assert "FAILED " not in output and "ERROR " not in output
    assert (
        "pg_race=" in result.stdout
        and "foundation_redis=" in result.stdout
        and "parser_runtime=" in result.stdout
    )
