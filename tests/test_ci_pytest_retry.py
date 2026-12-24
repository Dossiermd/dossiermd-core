"""scripts/ci_pytest_retry.py: retry failed tests once, report flakes, never hide a real failure."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from scripts.ci_pytest_retry import retry_args

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "ci_pytest_retry.py"

FLAKY = """
from pathlib import Path

def test_flaky():
    marker = Path(__file__).with_name("ran-once")
    if not marker.exists():
        marker.write_text("x")
        raise AssertionError("first run fails")

def test_steady():
    pass
"""


def _run(project: Path, *args: str) -> tuple[int, str, str]:
    (project / "pytest.ini").write_text("[pytest]\n")
    summary = project / "summary.md"
    env = {**os.environ, "GITHUB_STEP_SUMMARY": str(summary)}
    env.pop("PYTEST_ADDOPTS", None)
    result = subprocess.run(  # noqa: S603 — the repository script on a temp project
        [sys.executable, str(SCRIPT), *args],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
    )
    text = summary.read_text() if summary.exists() else ""
    return result.returncode, result.stdout, text


def test_a_test_that_passes_on_retry_passes_and_is_reported(tmp_path):
    (tmp_path / "test_x.py").write_text(FLAKY)
    code, out, summary = _run(tmp_path, "--", "test_x.py")
    assert code == 0, out
    assert "::warning title=Flaky test::test_x.py::test_flaky" in out
    assert "Flaky tests" in summary and "test_x.py::test_flaky" in summary
    # The retry ran only the failed test.
    assert "--last-failed" in out


def test_the_retry_can_start_from_clean_state(tmp_path):
    clean = tmp_path / "clean.sh"
    clean.write_text("#!/bin/sh\nrm signed-up\n")
    clean.chmod(0o755)
    (tmp_path / "test_x.py").write_text(
        "from pathlib import Path\n\ndef test_sign_up():\n"
        "    Path('signed-up').touch(exist_ok=False)\n"
        "    if not Path('blip').exists():\n"
        "        Path('blip').touch()\n        assert False\n"
    )
    code, out, _ = _run(tmp_path, "--before-retry", str(clean), "--", "test_x.py")
    assert code == 0, out
    assert "::warning title=Flaky test::test_x.py::test_sign_up" in out


def test_a_test_that_fails_twice_fails_the_step(tmp_path):
    (tmp_path / "test_x.py").write_text("def test_broken():\n    assert False\n")
    code, out, summary = _run(tmp_path, "--", "test_x.py")
    assert code == 1
    assert "Retrying 1 failed test(s)" in out
    assert "Failed twice" in summary and "test_x.py::test_broken" in summary
    assert "::warning" not in out


def test_mass_failure_is_not_retried(tmp_path):
    (tmp_path / "test_x.py").write_text(
        "def test_a():\n    assert False\n\ndef test_b():\n    assert False\n"
    )
    code, out, _ = _run(tmp_path, "--max-failures", "1", "--", "test_x.py")
    assert code == 1
    assert "not retrying" in out
    assert "--last-failed" not in out


def test_a_collection_error_is_not_retried(tmp_path):
    (tmp_path / "test_x.py").write_text("import does_not_exist\n")
    code, out, _ = _run(tmp_path, "--", "test_x.py")
    assert code == 2
    assert "Retrying" not in out


def test_no_selected_tests_passes_only_when_allowed(tmp_path):
    (tmp_path / "test_x.py").write_text(
        "import pytest\n\n" + "@pytest.mark.slow\ndef test_a():\n    pass\n"
    )
    assert _run(tmp_path, "--", "-m", "timing", "test_x.py")[0] == 5
    assert _run(tmp_path, "--allow-no-tests", "--", "-m", "timing", "test_x.py")[0] == 0


def test_retry_is_serial_and_appends_coverage():
    args = ["-m", "not network", "-n", "auto", "--cov=app", "--cov-report=xml"]
    assert retry_args(args) == [
        *args,
        "--last-failed",
        "--last-failed-no-failures",
        "none",
        "-n",
        "0",
        "--cov-append",
    ]
    assert retry_args(["tests/x.py"]) == [
        "tests/x.py",
        "--last-failed",
        "--last-failed-no-failures",
        "none",
    ]
