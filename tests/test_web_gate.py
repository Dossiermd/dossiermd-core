"""The web SPA suite must run before merge, from one reusable definition.

The vitest suite once ran only after merge, so a web dependency bump passed every pull-request
check and broke the default branch. web-gate.yml now runs web.yml on pull requests; any other
caller uses the same file, so the two cannot drift.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"


def _load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


def test_the_gate_and_the_alarm_call_the_same_definition() -> None:
    gate = _load("web-gate.yml")
    # PyYAML reads the bare `on:` key as True.
    assert set(gate[True]["pull_request"]["types"]) >= {"opened", "synchronize", "ready_for_review"}
    job = gate["jobs"]["web"]
    # The required check's name is "<calling job> / <called job>".
    assert job["name"] == "Pre-merge"
    assert job["uses"] == "./.github/workflows/web.yml"
    assert job["with"] == {"scope_to_changes": True}
    assert "draft" in job["if"]
    web = _load("web.yml")["jobs"]["web"]
    assert web["name"] == "Web SPA (lint + build + coverage + storybook)"
    runs = [step.get("run", "") for step in web["steps"]]
    for command in ("npm run test:coverage", "npm run test:pages", "npm run build"):
        assert command in runs, command


def test_every_expensive_step_waits_for_the_scope_decision() -> None:
    steps = _load("web.yml")["jobs"]["web"]["steps"]
    scope = next(i for i, step in enumerate(steps) if step.get("id") == "scope")
    assert "if" not in steps[scope]
    for step in steps[scope + 1 :]:
        assert step.get("if") == "steps.scope.outputs.run == 'true'", step


@pytest.mark.parametrize(
    ("changed", "scoped", "event", "expected"),
    [
        ("web/src/lib/useAuthRetry.ts", "true", "pull_request", "true"),
        ("web/package-lock.json", "true", "pull_request", "true"),
        ("shared/src/help/registry.ts", "true", "pull_request", "true"),
        # Read by web tests: the twin fixtures, the country policy, the viewer's Tailwind config.
        ("tests/fixtures/account_format_v1.json", "true", "pull_request", "true"),
        ("app/data/country_formats.v1.json", "true", "pull_request", "true"),
        ("viewer/tailwind.config.js", "true", "pull_request", "true"),
        (".github/workflows/web.yml", "true", "pull_request", "true"),
        ("app/main.py", "true", "pull_request", "false"),
        ("android/app/build.gradle.kts", "true", "pull_request", "false"),
        # Not scoped, or not a pull request: always in full.
        ("app/main.py", "false", "pull_request", "true"),
        ("app/main.py", "true", "push", "true"),
    ],
)
def test_the_scope_step_runs_for_web_inputs_only(
    tmp_path, changed, scoped, event, expected
) -> None:
    steps = _load("web.yml")["jobs"]["web"]["steps"]
    script = next(step for step in steps if step.get("id") == "scope")["run"]
    git = tmp_path / "git"
    git.write_text(f"#!/bin/sh\nprintf '%s\\n' 'README.md' '{changed}'\n")
    git.chmod(git.stat().st_mode | stat.S_IEXEC)
    output = tmp_path / "out"
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "SCOPED": scoped,
        "EVENT": event,
        "BASE": "master",
        "GITHUB_OUTPUT": str(output),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
    }
    subprocess.run(["bash", "-c", script], env=env, check=True, capture_output=True)  # noqa: S603,S607
    assert output.read_text().strip() == f"run={expected}"
