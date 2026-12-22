"""Pin the temporary form-write test selection until full adoption."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


# ↔ web/src/test/formWriteAdoption.test.ts: pin default and opt-in test selection.
@pytest.mark.parametrize("adoption", [None, "0", "1"])
def test_only_incomplete_form_write_adoption_is_opt_in(tmp_path, adoption):
    # Collect the real tests in a fresh interpreter so import-time marks see this env.
    report = tmp_path / "selection.json"
    script = """
import json
import sys
import pytest
from _pytest.skipping import evaluate_skip_marks

class Selection:
    def pytest_collection_finish(self, session):
        with open(sys.argv[1], "w") as output:
            json.dump({item.nodeid: evaluate_skip_marks(item) is not None
                       for item in session.items}, output)

raise SystemExit(pytest.main([
    "-p", "no:cacheprovider", "-W", "ignore", "--collect-only",
    "tests/test_form_write_inventory.py", "tests/test_contract.py",
], plugins=[Selection()]))
"""
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("DM_FORM_WRITE_ADOPTION", None)
    if adoption is not None:
        env["DM_FORM_WRITE_ADOPTION"] = adoption
    result = subprocess.run(  # noqa: S603 -- fixed local test collection, no external input
        [sys.executable, "-c", script, str(report)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    selected = json.loads(report.read_text())
    inventory = "tests/test_form_write_inventory.py::"
    assert selected[inventory + "test_every_backend_post_and_journal_put_is_classified"] is False
    assert selected[inventory + "test_form_endpoint_literals_are_registered"] is False
    assert selected[inventory + "test_adopted_kinds_use_registered_receipts[adopted]"] is False
    assert selected[inventory + "test_adopted_kinds_use_registered_receipts[complete]"] is (
        adoption != "1"
    )
    contracts = {
        node: skipped
        for node, skipped in selected.items()
        if "::test_every_adopted_operation_declares_key_and_real_responses[" in node
    }
    # 54 since the capability intake submit (/capabilities/intake/submit) was added;
    # 53 since its token-URL twin POST /shared/intake/{token} was retired (a fixed 410);
    # 54 since medication supply added the stock write (POST …/supplements/{id}/stock);
    # 53 since POST …/events/{id}/complete was removed (…/resolve names its day).
    assert len(contracts) == 53
    # The last three deferred uploads landed: every contract runs by default.
    uploads = ("/collections-", "/meal-photos-", "/workout-sessions/import-")
    assert sum(any(path in node for path in uploads) for node in contracts) == 3
    for node, skipped in contracts.items():
        assert skipped is False, node
    queue_cases = [
        skipped
        for node, skipped in selected.items()
        if "::test_queue_marker_validates_declared_success[" in node
    ]
    assert queue_cases == [False] * 15
    assert (
        selected["tests/test_contract.py::test_contract_fixture_matches_adopted_manifest"] is False
    )
