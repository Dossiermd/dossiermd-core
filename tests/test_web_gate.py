"""The web SPA suite must run before merge, from one reusable definition.

The vitest suite once ran only after merge, so a web dependency bump passed every pull-request
check and broke the default branch. ci.yml now runs web.yml on pull requests; any other
caller uses the same file, so the two cannot drift.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"


def _load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


def test_the_gate_and_the_alarm_call_the_same_definition() -> None:
    ci = _load("ci.yml")
    # PyYAML reads the bare `on:` key as True.
    assert set(ci[True]["pull_request"]["types"]) >= {"opened", "synchronize", "ready_for_review"}
    job = ci["jobs"]["web"]
    assert job["uses"] == "./.github/workflows/web.yml"
    assert job["with"] == {"scope_to_changes": True}
    assert "draft" in job["if"]
    jobs = _load("web.yml")["jobs"]
    web = jobs["web"]
    assert web["name"] == "Web SPA (lint + build + pages + storybook)"
    runs = [step.get("run", "") for step in web["steps"]]
    for command in ("npm run test:pages", "npm run build"):
        assert command in runs, command


def test_the_unit_suite_runs_in_shards_and_holds_the_floors_once_over_all_of_them() -> None:
    jobs = _load("web.yml")["jobs"]
    unit, coverage = jobs["unit"], jobs["coverage"]
    # The shards run only when the scope step said so, and fail on a failed test.
    assert unit["needs"] == "web" and unit["if"] == "needs.web.outputs.run == 'true'"
    assert jobs["web"]["outputs"] == {"run": "${{ steps.scope.outputs.run }}"}
    assert unit["strategy"]["fail-fast"] is False
    assert unit["strategy"]["matrix"]["shard"] == [1, 2, 3, 4]
    shard = next(s for s in unit["steps"] if s.get("name") == "Unit tests (this shard)")
    assert "--coverage" in shard["run"] and '--shard="$SHARD"' in shard["run"]
    assert "--reporter=blob" in shard["run"] and "continue-on-error" not in shard
    # Only the shards skip the floors (vitest.config.ts); the merge holds them.
    assert shard["env"]["DM_VITEST_SHARD"] == "1"
    config = (WORKFLOWS.parents[1] / "web" / "vitest.config.ts").read_text()
    assert "thresholds: process.env.DM_VITEST_SHARD ? {} : {" in config
    # The merge runs after a failed shard too, and then fails.
    assert coverage["needs"] == ["web", "unit"]
    assert coverage["if"] == "needs.web.outputs.run == 'true' && !cancelled()"
    guard = coverage["steps"][0]
    assert guard["env"] == {"SHARDS": "${{ needs.unit.result }}"}
    assert guard["run"] == 'test "$SHARDS" = success'
    merge = coverage["steps"][-1]
    assert "--merge-reports=.vitest/blob" in merge["run"] and "--coverage" in merge["run"]
    assert "DM_VITEST_SHARD" not in merge.get("env", {})
    assert not any("DM_VITEST_SHARD" in s.get("env", {}) for s in coverage["steps"])


def test_unit_tests_that_read_the_build_run_after_the_build_not_in_a_shard() -> None:
    # A shard installs and tests without building, so a test that reads dist/ or dist-policy/
    # failed there with ENOENT (the first sharded run). Each such test runs in the web job,
    # after `npm run build`, and every shard and the merge leave it out.
    web_src = WORKFLOWS.parents[1] / "web" / "src"
    readers = sorted(
        str(path.relative_to(web_src.parent))
        for path in web_src.rglob("*.test.ts*")
        if "dist-policy/" in path.read_text() or '"dist/' in path.read_text()
    )
    assert readers == ["src/browserPolicy.test.ts"]
    jobs = _load("web.yml")["jobs"]
    runs = [step.get("run", "") for step in jobs["web"]["steps"]]
    built = runs.index("npm run build")
    for reader in readers:
        assert runs.index(f"npx vitest run {reader}") > built
        shard = next(s for s in jobs["unit"]["steps"] if s.get("name") == "Unit tests (this shard)")
        assert f"--exclude {reader}" in shard["run"]
        assert f"--exclude {reader}" in jobs["coverage"]["steps"][-1]["run"]


def test_every_expensive_step_waits_for_the_scope_decision() -> None:
    steps = _load("web.yml")["jobs"]["web"]["steps"]
    scope = next(i for i, step in enumerate(steps) if step.get("id") == "scope")
    assert "if" not in steps[scope]
    for step in steps[scope + 1 :]:
        assert step.get("if") == "steps.scope.outputs.run == 'true'", step


def _scope(tmp_path, changed: str, scoped: str = "true", event: str = "pull_request") -> str:
    steps = _load("web.yml")["jobs"]["web"]["steps"]
    script = next(step for step in steps if step.get("id") == "scope")["run"]
    git = tmp_path / "git"
    git.write_text(f"#!/bin/sh\nprintf '%s\\n' 'README.md' '{changed}'\n")
    git.chmod(git.stat().st_mode | stat.S_IEXEC)
    output = tmp_path / "out"
    output.unlink(missing_ok=True)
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
    return output.read_text().strip()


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
        # And the phone and backend source: a phone-only change once broke the create-form audit
        # on main, because this lane was skipped for it.
        ("ios/DossierMD/UI/DialogSheet.swift", "true", "pull_request", "true"),
        ("android/app/src/main/java/com/dossiermd/ui/Screens.kt", "true", "pull_request", "true"),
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
    assert _scope(tmp_path, changed, scoped, event) == f"run={expected}"


def test_the_scope_covers_every_source_file_the_web_tests_read(tmp_path) -> None:
    root = WORKFLOWS.parents[1]
    # The directories the create-form audit walks.
    audit = (root / "web/src/test/formWriteCoverage.ts").read_text()
    walked = re.search(r"for \(const dir of \[(.*?)\]\) \{\n", audit)
    assert walked
    audited = re.findall(r'"([^"]+)"', walked.group(1))
    assert {"web/src", "android/app/src/main", "ios/DossierMD", "app/api"} <= set(audited)
    # The files outside web/ that a web test names by relative path, such as the twin vectors.
    named = {
        path
        for test in (root / "web/src").rglob("*.test.ts*")
        for path in re.findall(
            r"""["'`](?:\.\./)+((?:android|ios|app|admin|viewer|shared|tests)/[\w./-]+\.\w+)["'`]""",
            test.read_text(),
        )
        if (root / path).is_file()
    }
    assert "ios/DossierMDTests/TwinLogicTests.swift" in named
    assert "app/services/integration_registry.py" in named
    for path in [f"{directory}/New.swift" for directory in audited] + sorted(named):
        assert _scope(tmp_path, path) == "run=true", path
