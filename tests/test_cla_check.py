"""The CLA check (.github/workflows/cla.yml + .github/scripts/cla.cjs).

The workflow runs with the repository's write token on pull_request_target and issue_comment,
so its safety rests on never checking out a pull request's code. These tests pin that shape and
run the script's own node tests.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/cla.yml"
SCRIPT_TESTS = ROOT / ".github/scripts/cla.test.cjs"


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_the_check_runs_only_on_pull_requests_and_their_comments() -> None:
    on = _workflow()[True]  # YAML reads the bare key `on` as True
    assert set(on) == {"pull_request_target", "issue_comment"}
    assert on["issue_comment"]["types"] == ["created"]


def test_the_check_never_checks_out_pull_request_code() -> None:
    job = _workflow()["jobs"]["cla"]
    checkouts = [s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@")]
    assert len(checkouts) == 1
    options = checkouts[0]["with"]
    assert options["ref"] == "${{ github.event.repository.default_branch }}"
    assert options["persist-credentials"] is False
    assert options["sparse-checkout"] == ".github/scripts/cla.cjs"
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "github.event.pull_request.head" not in text
    assert "npm " not in text and "pip " not in text


def test_the_token_is_scoped_to_the_job() -> None:
    workflow = _workflow()
    assert workflow["permissions"] == {}
    assert workflow["jobs"]["cla"]["permissions"] == {
        "contents": "write",
        "pull-requests": "write",
        "issues": "write",
        "statuses": "write",
    }
    assert "github.repository == 'Dossiermd/dossiermd-core'" in workflow["jobs"]["cla"]["if"]


def test_every_action_is_pinned_by_commit() -> None:
    for step in _workflow()["jobs"]["cla"]["steps"]:
        ref = step["uses"].split("@", 1)[1]
        assert len(ref) == 40 and all(c in "0123456789abcdef" for c in ref), step["uses"]


def test_the_script_tests_pass() -> None:
    node = shutil.which("node")
    if node is None:
        if os.environ.get("CI"):
            pytest.fail("CI runs these tests with Node")
        pytest.skip("Node is required for the CLA script tests")
    result = subprocess.run(  # noqa: S603 -- fixed node test command, no untrusted input
        [node, "--test", str(SCRIPT_TESTS)], capture_output=True, text=True, cwd=ROOT, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
