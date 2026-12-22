"""The pull_request gates' "did this PR touch my paths?" checks must not race.

GitHub runs step scripts under ``bash -eo pipefail`` (and the gates add ``set -euo pipefail``).
``printf '%s\\n' "$changed" | grep -q PATTERN`` is then racy: ``grep -q`` exits on its first
match, the builtin ``printf`` still writing the rest of a long file list gets SIGPIPE, and
pipefail turns the pipeline's status into a failure — read as "no relevant files", so a REQUIRED
gate skipped its whole run. Measured on a ~600-file PR: 80 of 300 runs reported no match. A
here-string (``grep -q PATTERN <<< "$changed"``) has no pipe to break.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts import load_extension_env
from tests.edition import extension_tests

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
PIPED_GREP_Q = re.compile(r"""printf\s+['"]%s\\n['"]\s+"\$changed"\s*\|\s*grep\s+-q""")

# Paths of the hosted deployment that the extension tree adds to the backend scope.
try:
    _HOSTED_SCOPE_SAMPLES = extension_tests("ci_inputs").SCOPE_SAMPLES
except ImportError:
    _HOSTED_SCOPE_SAMPLES = ()


def test_no_gate_pipes_the_changed_file_list_into_grep_q() -> None:
    offenders = [
        f"{path.name}:{lineno}"
        for path in sorted(WORKFLOWS.glob("*.yml"))
        for lineno, line in enumerate(path.read_text().splitlines(), start=1)
        if PIPED_GREP_Q.search(line)
    ]
    assert offenders == [], f"racy piped grep -q under pipefail: {offenders}"


@pytest.mark.parametrize(
    ("filename", "job", "interpreter"),
    [
        ("backend.yml", "scope", "python3"),
        ("android.yml", "android", "python3"),
        ("viewer-gate.yml", "viewer", "python3"),
    ],
)
def test_patient_formatting_guard_runs_before_scope_and_expensive_setup(filename, job, interpreter):
    workflow = yaml.safe_load((WORKFLOWS / filename).read_text())
    steps = workflow["jobs"][job]["steps"]
    guard = next(
        (
            step
            for step in steps
            if step.get("run") == f"{interpreter} scripts/check_patient_formatting.py"
        ),
        None,
    )
    assert guard is not None, f"{filename} must enforce all shipped patient formatter boundaries"
    assert "if" not in guard and "continue-on-error" not in guard
    scope = next(step for step in steps if step.get("id") == "scope")
    assert steps.index(guard) < steps.index(scope)
    assert not any(
        any(tool in step.get("run", "") for tool in ("pip install", "uv sync", "npm ci"))
        for step in steps[: steps.index(guard)]
    )


def test_web_job_enforces_patient_formatting_before_dependency_install():
    root = WORKFLOWS.parents[1]
    scripts = json.loads((root / "web/package.json").read_text())["scripts"]
    assert scripts.get("check:formatting") == "python3 ../scripts/check_patient_formatting.py"
    steps = yaml.safe_load((WORKFLOWS / "web.yml").read_text())["jobs"]["web"]["steps"]
    guard = next((step for step in steps if step.get("run") == "npm run check:formatting"), None)
    assert guard is not None and guard.get("working-directory") == "web"
    assert "if" not in guard and "continue-on-error" not in guard
    assert not any("npm ci" in step.get("run", "") for step in steps[: steps.index(guard)])


def test_the_here_string_form_matches_a_long_list_every_time() -> None:
    # The shape the gates now use, on a list long enough that the piped form raced.
    script = r"""
set -euo pipefail
changed="$(printf 'app/api/x%s.py\n' $(seq 1 4000))"
misses=0
for _ in $(seq 1 50); do
  if grep -qE '^(app/|tests/)' <<< "$changed"; then :; else misses=$((misses+1)); fi
done
echo "$misses"
"""
    out = subprocess.run(  # noqa: S603 — fixed interpreter and a trusted, in-file script
        ["bash", "-c", script],  # noqa: S607 — bash from PATH, as the CI runner resolves it
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == "0"


def test_backend_scope_separates_dependency_changes_and_fails_open(tmp_path) -> None:
    import os

    import yaml

    workflow = yaml.safe_load((WORKFLOWS / "backend.yml").read_text())
    script = next(step for step in workflow["jobs"]["scope"]["steps"] if step.get("id") == "scope")[
        "run"
    ]
    cases = [
        ("app/main.py", "true", "pull_request", False, "true", "false"),
        ("parser_runner/algorithms.py", "true", "pull_request", False, "true", "false"),
        (".env.example", "true", "pull_request", False, "true", "false"),
        ("Makefile", "true", "pull_request", False, "true", "false"),
        # tests/test_openapi_compat.py reads the contract and its allowlist.
        ("openapi.json", "true", "pull_request", False, "true", "false"),
        ("openapi-compat-allowlist.json", "true", "pull_request", False, "true", "false"),
        ("unrelated/file.txt", "true", "pull_request", False, "false", "false"),
        ("app/main.py", "false", "pull_request", False, "true", "true"),
        ("unrelated/file.txt", "true", "push", False, "true", "true"),
        ("", "true", "pull_request", True, "true", "true"),
        # The workflow that runs every lane runs the whole suite; other CI files run a subset
        # (test_backend_scope_runs_only_client_readers_for_a_client_only_change).
        (".github/workflows/ci.yml", "true", "pull_request", False, "true", "false"),
        ("lefthook.yml", "true", "pull_request", False, "true", "false"),
        ("sha-local-artifact", "true", "pull_request", False, "true", "false"),
        ("unrelated/sha-local-artifact", "true", "pull_request", False, "false", "false"),
    ]
    dependencies = [
        "uv.lock",
        "pyproject.toml",
        "ai/pyproject.toml",
        "kms/pyproject.toml",
        "scripts/sast/pyproject.toml",
        "scripts/sast/uv.lock",
        "scripts/lock_python.py",
        "Dockerfile",
        "ai/Dockerfile",
        "kms/Dockerfile",
        "Dockerfile.dev",
        "new-folder/Dockerfile",
        "tests/test_python_locks.py",
        ".github/workflows/backend.yml",
    ]
    cases.extend(
        (path, "true", "pull_request", False, "false", "false")
        for path in (
            "notes/unrelated.md",
            "integrations/unrelated.py",
        )
    )
    # The extension tree, when this checkout has one, adds its own paths.
    extension = load_extension_env.load()
    if extension["DM_EXTENSION_DIR"]:
        cases.extend(
            (path, "true", "pull_request", False, "true", "false") for path in _HOSTED_SCOPE_SAMPLES
        )
        dependencies += [
            f"{extension['DM_EXTENSION_DIR']}/backend/requirements-extension.in",
            f"{extension['DM_EXTENSION_DIR']}/backend/requirements-extension.txt",
        ]
    cases.extend((path, "true", "pull_request", False, "true", "true") for path in dependencies)
    for changed, scoped, event, diff_fails, run, locks in cases:
        output = tmp_path / "output"
        output.write_text("")
        env = {
            **os.environ,
            **extension,
            "SCOPED": scoped,
            "EVENT": event,
            "BASE": "master",
            "CHANGED": changed,
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        }
        git = "git() { return 1; }\n" if diff_fails else 'git() { printf "%s\\n" "$CHANGED"; }\n'
        result = subprocess.run(  # noqa: S603 — repository workflow with a local git fixture
            ["bash", "-c", git + script],  # noqa: S607 — bash matches the CI runner
            env=env,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        assert dict(line.split("=", 1) for line in output.read_text().splitlines()) == {
            "run": run,
            "locks": locks,
            "tests": "",
        }, (changed, scoped, event)


@pytest.mark.parametrize(
    ("changed", "run"),
    [
        ("web/src/lib/sleep.ts", "true"),
        (
            "android/app/src/main/java/com/dossiermd/ui/SleepScreen.kt\nguides/ISSUE_GUIDE.md",
            "true",
        ),
        # A CI-only change runs the tests that read CI files.
        (".github/workflows/security.yml\n.github/scripts/cla.cjs", "true"),
    ],
)
def test_backend_scope_runs_only_client_readers_for_a_client_only_change(tmp_path, changed, run):
    # A client-only pull request runs the client-reading subset.
    workflow = yaml.safe_load((WORKFLOWS / "backend.yml").read_text())
    script = next(step for step in workflow["jobs"]["scope"]["steps"] if step.get("id") == "scope")[
        "run"
    ]
    output = tmp_path / "output"
    output.write_text("")
    env = {
        **os.environ,
        "SCOPED": "true",
        "EVENT": "pull_request",
        "BASE": "master",
        "CHANGED": changed,
        "GITHUB_OUTPUT": str(output),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
    }
    result = subprocess.run(  # noqa: S603 — repository workflow with a local git fixture
        ["bash", "-c", 'git() { printf "%s\\n" "$CHANGED"; }\n' + script],  # noqa: S607
        env=env,
        capture_output=True,
        text=True,
        cwd=WORKFLOWS.parent.parent,
    )
    assert result.returncode == 0, result.stderr
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert values["run"] == run and values["locks"] == "false"
    tests = values["tests"].split(" ")
    assert "tests/test_select_backend_tests.py" in tests
    assert all(re.fullmatch(r"tests/[A-Za-z0-9_/]+\.py", test) for test in tests)


def _backend_jobs() -> dict:
    return yaml.safe_load((WORKFLOWS / "backend.yml").read_text())["jobs"]


def _step(job: dict, prefix: str) -> dict:
    return next(s for s in job["steps"] if s.get("name", "").startswith(prefix))


def test_backend_test_steps_take_the_subset_from_the_environment() -> None:
    jobs = _backend_jobs()
    for job, name in (("shard", "Tests + coverage"), ("checks", "Timing-sensitive tests")):
        step = _step(jobs[job], name)
        # Pull-request file names reach the shell only through the environment.
        assert step["env"]["TESTS"] == "${{ needs.scope.outputs.tests }}"
        assert "outputs.tests" not in step["run"]
        assert "python scripts/ci_pytest_retry.py --allow-no-tests --" in step["run"]


def test_timing_tests_leave_the_shards_for_the_checks_job() -> None:
    jobs = _backend_jobs()
    main = _step(jobs["shard"], "Tests + coverage")
    timing = _step(jobs["checks"], "Timing-sensitive tests")
    assert "-m 'not network and not timing' -n auto" in main["run"]
    assert "-m 'timing and not network' -n 4" in timing["run"]
    assert not any("Timing" in s.get("name", "") for s in jobs["shard"]["steps"])
    # Both hand their coverage to the `backend` job, which holds the floor over the whole.
    for step in (main, timing):
        assert "--cov=app --cov-report= --cov-fail-under=0" in step["run"]
    assert "mv .coverage coverage-timing.data" in timing["run"]


def test_backend_suite_runs_in_hash_shards() -> None:
    jobs = _backend_jobs()
    shard = jobs["shard"]
    assert shard["needs"] == "scope" and shard["if"] == "needs.scope.outputs.run == 'true'"
    assert shard["strategy"]["fail-fast"] is False
    assert shard["strategy"]["matrix"]["shard"] == list(range(1, 13))
    main = _step(shard, "Tests + coverage")
    assert main["env"]["SHARD"] == "${{ matrix.shard }}/${{ strategy.job-total }}"
    assert '-p tests.ci_shard --shard "$SHARD"' in main["run"]
    upload = next(
        s for s in shard["steps"] if s.get("uses", "").startswith("actions/upload-artifact@")
    )
    assert upload["with"]["name"] == "backend-coverage-shard-${{ matrix.shard }}"
    assert upload["if"] == "${{ !cancelled() }}"
    # A public workflow runs on GitHub's runners only: a fork pull request must never reach
    # a self-hosted machine.
    for name, job in jobs.items():
        if "uses" not in job:
            assert job["runs-on"] == "ubuntu-latest", name


def test_network_lock_gate_runs_after_tests_even_after_failure() -> None:
    checks = _backend_jobs()["checks"]
    lock = _step(checks, "Check Python hash locks")
    timing = _step(checks, "Timing-sensitive tests")
    assert checks["steps"].index(lock) > checks["steps"].index(timing)
    assert lock["if"] == "${{ !cancelled() && needs.scope.outputs.locks == 'true' }}"
    assert "continue-on-error" not in lock
    assert "python scripts/lock_python.py --check" in lock["run"]
    assert "pytest -q -m network tests/test_python_locks.py" in lock["run"]
    assert "-m 'not network and not timing'" in _step(_backend_jobs()["shard"], "Tests")["run"]


def test_tests_and_patch_coverage_run_after_lint_failures() -> None:
    jobs = _backend_jobs()
    # The shards never wait on lint; inside `checks`, every step after lint still runs.
    assert jobs["shard"]["needs"] == "scope"
    lint = _step(jobs["checks"], "Lint (ruff)")
    for step in jobs["checks"]["steps"][jobs["checks"]["steps"].index(lint) + 1 :]:
        assert "!cancelled()" in step["if"], step
    patch = _step(jobs["backend"], "Patch coverage")
    assert (
        patch["if"]
        == "${{ needs.scope.outputs.run == 'true' && github.event_name == 'pull_request' }}"
    )
    assert "continue-on-error" not in _step(jobs["shard"], "Tests + coverage")


@pytest.mark.parametrize(
    ("scope", "run", "checks", "shards", "ok"),
    [
        ("success", "true", "success", "success", True),
        ("success", "false", "skipped", "skipped", True),
        ("failure", "", "skipped", "skipped", False),  # e.g. the decimal-input guard failed
        ("success", "true", "success", "failure", False),
        ("success", "true", "failure", "success", False),
        ("success", "true", "success", "skipped", False),
        ("success", "true", "cancelled", "success", False),
    ],
)
def test_the_reported_backend_check_refuses_unless_every_job_succeeded(
    tmp_path, scope, run, checks, shards, ok
) -> None:
    backend = _backend_jobs()["backend"]
    assert backend["name"] == "Backend (lint + types + tests + coverage)"
    assert backend["needs"] == ["scope", "checks", "shard"]
    assert backend["if"] == "${{ !cancelled() }}"
    refuse = backend["steps"][0]
    assert "if" not in refuse and refuse["env"]["SHARDS"] == "${{ needs.shard.result }}"
    result = subprocess.run(  # noqa: S603 — the workflow's own step script
        ["bash", "-c", refuse["run"]],  # noqa: S607
        env={
            **os.environ,
            "SCOPE": scope,
            "RUN": run,
            "CHECKS": checks,
            "SHARDS": shards,
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        },
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is ok, result.stdout


def test_the_backend_check_holds_the_floor_over_every_shard() -> None:
    backend = _backend_jobs()["backend"]
    download = next(
        s for s in backend["steps"] if s.get("uses", "").startswith("actions/download-artifact@")
    )
    assert download["with"]["pattern"] == "backend-coverage-*"
    combine = _step(backend, "Combine coverage")
    assert "coverage combine coverage-data/*.data" in combine["run"]
    # The floor is pyproject's fail_under; only a client-only subset turns it off.
    assert '[ -z "$TESTS" ] || floor="--fail-under=0"' in combine["run"]
    assert "coverage report $floor" in combine["run"]
    # coverage xml exits 2 below fail_under as well, so it must take the same floor,
    # or every subset run fails on the full-suite floor.
    assert "coverage xml $floor" in combine["run"]
    assert re.search(r"^\s*coverage xml\s*$", combine["run"], re.MULTILINE) is None


@pytest.mark.parametrize(
    ("filename", "permissions"),
    [
        ("backend.yml", {"contents": "read"}),
        ("security.yml", {"contents": "read"}),
        ("catalog-releases.yml", {"contents": "read", "issues": "write"}),
    ],
)
def test_workflow_and_job_token_scopes(filename, permissions):
    workflow = yaml.safe_load((WORKFLOWS / filename).read_text())
    assert workflow["permissions"] == permissions
    for job in workflow["jobs"].values():
        assert "permissions" not in job


def test_viewer_scope_runs_only_for_viewer_inputs_and_fails_open(tmp_path) -> None:
    import os

    workflow = yaml.safe_load((WORKFLOWS / "viewer-gate.yml").read_text())
    steps = workflow["jobs"]["viewer"]["steps"]
    scope = next(step for step in steps if step.get("id") == "scope")
    # The job always runs on a ready PR; only the work is skipped. Its caller in ci.yml holds the
    # draft skip, which blocks nothing (see below).
    assert "if" not in workflow["jobs"]["viewer"]
    assert ci_caller("viewer-gate.yml")["if"] == DRAFT_SKIP
    after = steps[steps.index(scope) + 1 :]
    assert all(
        step.get("if") in ("steps.scope.outputs.run == 'true'", "failure()") for step in after
    )
    cases = [
        ("viewer/src/App.tsx", "pull_request", False, "true"),
        ("web/src/lib/sleep.ts", "pull_request", False, "true"),
        ("web/package-lock.json", "pull_request", False, "true"),
        ("shared/src/index.ts", "pull_request", False, "true"),
        ("app/export/viewer_assets/app.js", "pull_request", False, "true"),
        ("package-lock.json", "pull_request", False, "true"),
        (".github/workflows/viewer-gate.yml", "pull_request", False, "true"),
        ("examples/unrelated.tf", "pull_request", False, "false"),
        ("app/config.py", "pull_request", False, "false"),
        ("android/app/src/test/NotAViewerInput.kt", "pull_request", False, "false"),
        ("examples/x.tf", "push", False, "true"),
        ("", "pull_request", True, "true"),
    ]
    for changed, event, diff_fails, run in cases:
        output = tmp_path / "output"
        output.write_text("")
        env = {
            **os.environ,
            "EVENT": event,
            "BASE": "master",
            "CHANGED": changed,
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        }
        git = "git() { return 1; }\n" if diff_fails else 'git() { printf "%s\\n" "$CHANGED"; }\n'
        result = subprocess.run(  # noqa: S603 — repository workflow with a local git fixture
            ["bash", "-c", git + scope["run"]],  # noqa: S607 — bash matches the CI runner
            env=env,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        assert output.read_text().splitlines() == [f"run={run}"], (changed, event)


def test_web_scope_runs_for_every_source_tree_the_web_tests_read(tmp_path) -> None:
    import os

    root = WORKFLOWS.parent.parent
    workflow = yaml.safe_load((WORKFLOWS / "web.yml").read_text())
    scope = next(
        step
        for job in workflow["jobs"].values()
        for step in job["steps"]
        if step.get("id") == "scope"
    )
    # The create-form audit walks these directories; a new one there must be in the scope too.
    audit = (root / "web/src/test/formWriteCoverage.ts").read_text()
    walked = re.search(r"for \(const dir of \[(.*?)\]\) \{\n", audit)
    assert walked
    audited = [name for name in re.findall(r'"([^"]+)"', walked.group(1))]
    assert {"web/src", "android/app/src/main", "ios/DossierMD", "app/api"} <= set(audited)
    # Files outside web/ that a web test names in a relative path, such as the twin vectors.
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
    cases = [(f"{directory}/New.swift", "true") for directory in audited]
    cases += [(path, "true") for path in sorted(named)]
    cases += [("admin/src/App.tsx", "true"), ("devdocs/docs/intro.md", "false")]
    for changed, run in cases:
        output = tmp_path / "output"
        output.write_text("")
        env = {
            **os.environ,
            "SCOPED": "true",
            "EVENT": "pull_request",
            "BASE": "main",
            "CHANGED": changed,
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        }
        result = subprocess.run(  # noqa: S603 — repository workflow with a local git fixture
            ["bash", "-c", 'git() { printf "%s\\n" "$CHANGED"; }\n' + scope["run"]],  # noqa: S607
            env=env,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        assert output.read_text().splitlines() == [f"run={run}"], changed


def test_ios_scope_runs_only_for_ios_inputs_and_fails_open(tmp_path) -> None:
    import os

    assert ci_caller("ios.yml")["with"] == {"scope_to_changes": True}
    assert ci_caller("ios.yml")["if"] == DRAFT_SKIP
    assert ci_caller("ios-tests.yml")["with"] == {"scope_to_changes": True}
    assert ci_caller("ios-tests.yml")["if"] == DRAFT_SKIP
    build = yaml.safe_load((WORKFLOWS / "ios.yml").read_text())["jobs"]
    tests = yaml.safe_load((WORKFLOWS / "ios-tests.yml").read_text())["jobs"]
    assert set(build) == {"build"} and set(tests) == {"unit-tests"}
    scopes = []
    for job in (build["build"], tests["unit-tests"]):
        steps = job["steps"]
        scope = next(step for step in steps if step.get("id") == "scope")
        # Every step after the scope check is skipped with it; the scope step itself always runs.
        assert "if" not in scope
        assert all(
            "steps.scope.outputs.run == 'true'" in step["if"]
            for step in steps[steps.index(scope) + 1 :]
        )
        scopes.append(scope)

    # Both jobs decide on the same paths, so neither skips a change the other runs for.
    def paths(scope: dict) -> list[str]:
        return [
            line.strip()
            for line in scope["run"].splitlines()
            if line.strip().startswith("pattern=")
        ]

    assert paths(scopes[0]) == paths(scopes[1]) and len(paths(scopes[0])) == 1
    scope = scopes[0]
    cases = [
        ("ios/DossierMD/Screens/GrowthScreen.swift", "pull_request", False, "true"),
        ("ios/DossierMDTests/TwinLogicTests.swift", "pull_request", False, "true"),
        ("ios/project.yml", "pull_request", False, "true"),
        ("tests/fixtures/account_format_v1.json", "pull_request", False, "true"),
        ("shared/tno-pins.json", "pull_request", False, "true"),
        ("NOTICE", "pull_request", False, "true"),
        (".github/workflows/ios.yml", "pull_request", False, "true"),
        (".github/workflows/ios-tests.yml", "pull_request", False, "true"),
        ("scripts/ios_test_report.py", "pull_request", False, "true"),
        ("app/services/integration_registry.py", "pull_request", False, "true"),
        ("web/src/lib/formWriteSites.json", "pull_request", False, "true"),
        (
            "android/app/src/main/java/com/dossiermd/ui/StaysChooser.kt",
            "pull_request",
            False,
            "true",
        ),
        (
            "android/app/src/main/java/com/dossiermd/ui/SleepScreen.kt",
            "pull_request",
            False,
            "false",
        ),
        ("tests/test_labs.py", "pull_request", False, "false"),
        ("web/src/lib/sleep.ts", "pull_request", False, "false"),
        ("web/src/lib/sleep.ts", "workflow_dispatch", False, "true"),
        ("", "pull_request", True, "true"),
    ]
    for changed, event, diff_fails, run in cases:
        output = tmp_path / "output"
        output.write_text("")
        env = {
            **os.environ,
            "SCOPED": "true",
            "EVENT": event,
            "BASE": "main",
            "CHANGED": changed,
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        }
        git = "git() { return 1; }\n" if diff_fails else 'git() { printf "%s\\n" "$CHANGED"; }\n'
        result = subprocess.run(  # noqa: S603 — repository workflow with a local git fixture
            ["bash", "-c", git + scope["run"]],  # noqa: S607 — bash matches the CI runner
            env=env,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        assert output.read_text().splitlines() == [f"run={run}"], (changed, event)


SKIPPED_ANDROID = "CI (Android skipped)"
# A stand-in `gh` that applies each call's --jq filter to a fixture of CI runs, and logs calls.
GH_STUB = r"""#!/bin/sh
echo "$*" >> "$GH_LOG"
[ "$1 $2" = "workflow run" ] && exit 0
while [ $# -gt 0 ]; do
  [ "$1" = "--jq" ] && exec jq -c "$2" "$GH_RUNS"
  shift
done
cat "$GH_RUNS"
"""


def _step_script(workflow: str, job: str, name: str) -> str:
    steps = yaml.safe_load((WORKFLOWS / workflow).read_text())["jobs"][job]["steps"]
    return next(step for step in steps if step.get("name") == name)["run"]


# The workflow steps pipe gh's output into `jq` too. GitHub runners ship the binary, our test
# image does not, so this stand-in (the PyPI `jq` package; `-c`/`-r`, stdin or a file) goes first
# on PATH and both the gh stub above and the scripts resolve the same `jq` everywhere.
JQ_STUB = f"""#!{sys.executable}
import json, sys, jq
args = sys.argv[1:]
rest = [a for a in args if not a.startswith("-")]
if set(args) - set(rest) - {{"-c", "-r"}}:
    sys.exit(f"jq stand-in: unsupported flag in {{args}}; extend JQ_STUB")
text = open(rest[1]).read() if len(rest) > 1 else sys.stdin.read()
for out in jq.compile(rest[0]).input_text(text).all():
    raw = "-r" in args and isinstance(out, str)
    print(out if raw else json.dumps(out, separators=(",", ":"), ensure_ascii=False))
"""


def _run_with_runs(tmp_path: Path, script: str, runs: list[dict], **env: str):
    for name, body in (("gh", GH_STUB), ("jq", JQ_STUB), ("sleep", "#!/bin/sh\n")):
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(0o755)
    (tmp_path / "runs.json").write_text(json.dumps({"workflow_runs": runs}))
    log = tmp_path / "gh.log"
    log.touch()
    result = subprocess.run(  # noqa: S603 — fixed interpreter and a trusted workflow script
        ["bash", "-c", script],  # noqa: S607 — bash from PATH, as the CI runner resolves it
        env={
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "GH_RUNS": str(tmp_path / "runs.json"),
            "GH_LOG": str(log),
            "SHA": "abc123",
            "REPO": "owner/repo",
            "SKIP_CI": "false",
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return result, log.read_text()


# Draft pull requests run no lane (Actions-minute cost, pre-launch): work in a draft, mark it
# ready for the final checks. The skip is job-level so a draft push bills only `CI passed`, which
# fails on a draft; `ready_for_review` re-runs the gate.
#
# The core's one pull_request gate is ci.yml: every lane is a reusable workflow it calls, and its
# `CI passed` job is the one required check.
PR_GATES = ("ci.yml",)
# The lanes ci.yml calls. None of them runs on pull_request by itself.
CI_LANES = {
    "backend": "backend.yml",
    "android": "android.yml",
    "ios": "ios.yml",
    "ios-tests": "ios-tests.yml",
    "web": "web.yml",
    "viewer": "viewer-gate.yml",
    "docs": "docs-gate.yml",
    "api-compat": "api-compat-gate.yml",
    "secret-scan": "secret-scan.yml",
    "sharing-portability": "sharing-portability-browser-gate.yml",
    "lint": "lint.yml",
    "web-browser": "web-browser.yml",
    "browser-session-policy": "browser-session-policy.yml",
    "selfhost": "selfhost.yml",
    "clinical": "clinical-correctness-gate.yml",
}
# The lanes that start the whole app and skip when scripts/ci_changes.py says nothing the app runs
# changed. Every other lane decides for itself (its scope step) and only skips drafts here.
APP_LANES = {"web-browser", "browser-session-policy", "selfhost"}
# Lanes that run on every pull request but that `CI passed` does not need yet, with the file that
# says when they will. Only the iOS tests, while ios/known-test-failures.txt is not empty.
ADVISORY_LANES = {"ios-tests": "ios/known-test-failures.txt"}
# An extension tree's own pull_request gates, listed beside its tests.
try:
    _EXTENSION_PR_GATES = extension_tests("ci_inputs").PR_GATES
except ImportError:
    _EXTENSION_PR_GATES = ()
DRAFT_SKIP = "github.event_name != 'pull_request' || !github.event.pull_request.draft"
# pull_request workflows that are not gates, and why they need no draft skip: none in the core;
# an extension tree lists its own beside its tests.
try:
    NOT_GATES: dict[str, str] = dict(extension_tests("ci_inputs").NOT_GATES)
except ImportError:
    NOT_GATES = {}


def ci_caller(filename: str) -> dict:
    """The ci.yml job that calls this lane."""
    jobs = yaml.safe_load((WORKFLOWS / "ci.yml").read_text())["jobs"]
    (job,) = [job for job in jobs.values() if job.get("uses") == f"./.github/workflows/{filename}"]
    return job


@pytest.mark.parametrize("filename", _EXTENSION_PR_GATES)
def test_gates_skip_draft_pull_requests_and_run_when_marked_ready(filename: str) -> None:
    check_draft_aware_gate(filename)


def check_draft_aware_gate(filename: str) -> None:
    workflow = yaml.safe_load((WORKFLOWS / filename).read_text())
    triggers = workflow[True]  # PyYAML reads `on:` as True
    assert set(triggers["pull_request"]["types"]) == {
        "opened",
        "synchronize",
        "reopened",
        "ready_for_review",
    }
    assert "workflow_dispatch" in triggers
    for name, job in workflow["jobs"].items():
        assert job["if"] == DRAFT_SKIP, (filename, name)


def test_ci_runs_every_lane_on_ready_pull_requests_and_skips_drafts() -> None:
    workflow = yaml.safe_load((WORKFLOWS / "ci.yml").read_text())
    triggers = workflow[True]
    assert set(triggers["pull_request"]) == {"types"}, "no path filter on the one gate"
    assert set(triggers["pull_request"]["types"]) == {
        "opened",
        "synchronize",
        "reopened",
        "ready_for_review",
    }
    assert "workflow_dispatch" in triggers
    assert workflow["permissions"] == {"contents": "read"}
    # A new push cancels the run in progress for the same pull request.
    assert workflow["concurrency"] == {
        "group": "ci-${{ github.event.pull_request.number || github.ref }}",
        "cancel-in-progress": True,
    }
    jobs = workflow["jobs"]
    lanes = {name: job["uses"] for name, job in jobs.items() if "uses" in job}
    assert lanes == {name: f"./.github/workflows/{f}" for name, f in CI_LANES.items()}
    assert jobs["changes"]["if"] == DRAFT_SKIP
    for name in CI_LANES:
        job = jobs[name]
        assert "continue-on-error" not in job and "secrets" not in job, name
        if name in APP_LANES:
            # The draft skip reaches them through `changes`, which a draft skips.
            assert job["needs"] == "changes", name
            assert job["if"] == "needs.changes.outputs.app == 'true'", name
        else:
            assert job["if"] == DRAFT_SKIP and "needs" not in job, name


def test_ci_passed_needs_every_job_and_fails_on_anything_but_success_or_skip() -> None:
    workflow = yaml.safe_load((WORKFLOWS / "ci.yml").read_text())
    jobs = workflow["jobs"]
    passed = jobs["passed"]
    assert passed["name"] == "CI passed"
    # A lane missing here could fail without failing the required check.
    assert set(passed["needs"]) == set(jobs) - {"passed"} - set(ADVISORY_LANES)
    # An advisory lane is advisory only while its reason stands.
    for lane, reason in ADVISORY_LANES.items():
        assert lane in jobs and lane not in passed["needs"], lane
        listed = [
            line.split("#", 1)[0].strip()
            for line in (WORKFLOWS.parent.parent / reason).read_text().splitlines()
        ]
        assert any(listed), (
            f"{reason} is empty: add {lane} to CI passed and drop it from ADVISORY_LANES"
        )
    # A skipped required check passes, so it never skips: not after a failed lane, not in a
    # cancelled run and not on a draft. A draft's skipped result stayed the latest `CI passed` on
    # the head while the ready run's lanes ran, so the pull request was mergeable before any CI.
    assert passed["if"] == "${{ always() }}"
    draft, step = passed["steps"]
    assert draft["if"] == "github.event_name == 'pull_request' && github.event.pull_request.draft"
    out = subprocess.run(["bash", "-c", draft["run"]], capture_output=True, text=True, check=False)  # noqa: S603, S607
    assert out.returncode == 1 and "::error::" in out.stdout, out
    assert "if" not in step
    assert step["env"] == {"RESULTS": "${{ toJSON(needs) }}"}
    for results, code in (
        ({"a": "success", "b": "skipped"}, 0),
        ({"a": "success", "b": "failure"}, 1),
        ({"a": "cancelled"}, 1),
    ):
        env = {**os.environ, "RESULTS": json.dumps({k: {"result": v} for k, v in results.items()})}
        out = subprocess.run(  # noqa: S603 — fixed interpreter, the workflow's own script
            ["bash", "-c", step["run"]],  # noqa: S607
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert out.returncode == code, (results, out.stdout, out.stderr)


def test_ci_lanes_are_reusable_and_run_on_no_pull_request_of_their_own() -> None:
    for filename in CI_LANES.values():
        triggers = yaml.safe_load((WORKFLOWS / filename).read_text())[True]
        assert "workflow_call" in triggers, filename
        assert "pull_request" not in triggers and "pull_request_target" not in triggers, filename


def test_every_pull_request_workflow_is_a_draft_aware_gate() -> None:
    for path in sorted(WORKFLOWS.glob("*.yml")):
        triggers = yaml.safe_load(path.read_text()).get(True)
        listed = triggers if isinstance(triggers, (list, dict)) else [triggers]
        if "pull_request" in listed and path.name not in NOT_GATES:
            assert path.name in (*PR_GATES, *_EXTENSION_PR_GATES), (
                f"{path.name} runs on pull_request but skips no drafts"
            )


def test_api_compat_gate_always_reports_and_compares_with_the_merge_base(tmp_path) -> None:
    workflow = yaml.safe_load((WORKFLOWS / "api-compat-gate.yml").read_text())
    assert workflow["permissions"] == {"contents": "read"}
    # No path filter and no scope step: the job is seconds long, and a required check must
    # always produce a check run on a ready pull request.
    assert "pull_request" not in workflow[True]
    assert ci_caller("api-compat-gate.yml")["if"] == DRAFT_SKIP
    assert workflow[True]["workflow_dispatch"]["inputs"]["base"]["default"] == ""
    assert workflow[True]["workflow_call"]["inputs"]["base"]["default"] == ""
    assert list(workflow["jobs"]) == ["compat"]
    job = workflow["jobs"]["compat"]
    assert job["name"] == "OpenAPI compatibility (released clients)"
    assert "if" not in job
    assert job["runs-on"] == "ubuntu-latest"
    assert not {"permissions", "continue-on-error", "services", "container"} & job.keys()
    checkout, load, check = job["steps"]
    assert load["run"] == "python3 scripts/load_extension_env.py"
    # The pin every other gate uses; nothing else is installed or downloaded.
    assert checkout["uses"] == "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
    assert checkout["with"] == {"fetch-depth": 0, "persist-credentials": False}
    assert "uses" not in check and "if" not in check and "continue-on-error" not in check
    # Refs reach the shell through the environment only.
    assert check["env"] == {
        "BASE": "${{ github.base_ref || inputs.base || github.event.repository.default_branch }}"
    }
    assert "${{" not in check["run"]
    assert "pip install" not in check["run"] and "npm" not in check["run"]

    # Run the step with stand-ins: the base is the MERGE BASE, and no merge base fails closed.
    for name, body in (
        ("git", '#!/bin/sh\necho "$*" >> "$LOG"\n[ -n "$NO_BASE" ] && exit 1\necho abc123\n'),
        ("python3", '#!/bin/sh\necho "$*" >> "$LOG"\nexit "$PYTHON_STATUS"\n'),
    ):
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(0o755)
    extension = load_extension_env.load()
    for no_base, status, expected in (("", "0", 0), ("", "1", 1), ("1", "0", 1)):
        log = tmp_path / "log"
        log.write_text("")
        result = subprocess.run(  # noqa: S603 — the workflow's own step script
            ["bash", "-c", check["run"]],  # noqa: S607
            env={
                "PATH": f"{tmp_path}:{os.environ['PATH']}",
                "BASE": "feat/x",
                "LOG": str(log),
                "NO_BASE": no_base,
                "PYTHON_STATUS": status,
                **extension,
            },
            capture_output=True,
            text=True,
        )
        assert result.returncode == expected, result.stdout + result.stderr
        calls = log.read_text().splitlines()
        assert calls[0] == "merge-base origin/feat/x HEAD"
        if no_base:
            assert len(calls) == 1 and "::error::" in result.stdout
        else:
            checks = [call for call in calls if call.startswith("scripts/")]
            assert checks[0] == (
                "scripts/check_openapi_compat.py --base abc123:openapi.json --head openapi.json"
            )
            # An extension tree's full edition is checked against its own base too.
            full = f"{extension['DM_EXTENSION_DIR']}/openapi.json"
            if extension["DM_EXTENSION_DIR"] and status == "0":
                assert checks[-1] == (
                    f"scripts/check_openapi_compat.py --base abc123:{full} --head {full}"
                )
    assert (WORKFLOWS.parents[1] / "scripts/check_openapi_compat.py").is_file()


def test_browser_session_gate_uses_locked_local_harness_and_failure_only_artifacts():
    workflow = yaml.safe_load((WORKFLOWS / "browser-session-policy.yml").read_text())
    job = workflow["jobs"]["browser"]
    assert job["name"] == "browser-session-policy"
    assert "if" not in job
    assert ci_caller("browser-session-policy.yml")["needs"] == "changes"
    assert workflow["permissions"] == {"contents": "read"}
    assert all("@sha256:" in service["image"] for service in job["services"].values())
    steps = job["steps"]
    assert any(step.get("with", {}).get("python-version") == "3.14" for step in steps)
    assert any(step.get("with", {}).get("node-version") == "24" for step in steps)
    script = "\n".join(step.get("run", "") for step in steps)
    assert "uv sync --locked" in script
    assert "scripts/run_browser_sessions.mjs" in script
    assert "DM_SESSION_E2E_PROFILE" in job["env"]
    # The stack is throwaway, so failure traces are uploaded: SHA-pinned, failure-only, short-lived.
    uploads = [step for step in steps if "upload-artifact" in step.get("uses", "")]
    assert len(uploads) == 1
    assert re.search(r"@[0-9a-f]{40}\b", uploads[0]["uses"])
    assert uploads[0]["if"] == "failure()"
    assert uploads[0]["with"]["retention-days"] <= 7


def test_browser_session_gate_runs_the_isolated_operator_console_suite_after_locked_installs():
    steps = yaml.safe_load((WORKFLOWS / "browser-session-policy.yml").read_text())["jobs"][
        "browser"
    ]["steps"]
    install = next(
        i for i, step in enumerate(steps) if "npm --prefix admin ci" in step.get("run", "")
    )
    runner = [
        i
        for i, step in enumerate(steps)
        if step.get("working-directory") == "web"
        and step.get("run") == "./node_modules/.bin/vitest run --config vitest.operator.config.ts"
    ]
    assert len(runner) == 1 and runner[0] > install
    assert (WORKFLOWS.parents[1] / "web/vitest.operator.config.ts").is_file()


def test_sharing_browser_gate_installs_its_locked_chromium_before_tests():
    workflow = yaml.safe_load((WORKFLOWS / "sharing-portability-browser-gate.yml").read_text())
    job = next(iter(workflow["jobs"].values()))
    steps = job["steps"]
    expected = (
        "npm ci --ignore-scripts",
        "node --test project-discovery.test.cjs",
        # --with-deps apt-gets with sudo: hosted only (the self-hosted image has the libraries).
        "npx playwright install --with-deps chromium",
        "npx playwright test --project=sharing-portability-browser",
    )
    positions = []
    for command in expected:
        matches = [
            index
            for index, step in enumerate(steps)
            if step.get("working-directory") == "web/e2e" and step.get("run") == command
        ]
        assert len(matches) == 1, command
        step = steps[matches[0]]
        assert step["if"] == "steps.scope.outputs.run == 'true'"
        positions.append(matches[0])
    assert positions == sorted(positions)
    # The CI-only admission reset targets this job's own Redis service and nothing else.
    tests = steps[positions[-1]]
    assert tests["env"] == {"E2E_PORTABILITY_REDIS_CONTAINER": "${{ job.services.redis.id }}"}
    assert job["runs-on"] == "ubuntu-latest"
    assert job["env"]["DM_REDIS_URL"] == "redis://127.0.0.1:6379/15"


def test_sharing_browser_gate_enables_hub_builder_between_migration_and_startup():
    # doctor-sharing.spec.ts shares a note-only hub; hub_builder is seeded OFF and
    # the spec FAILS (never skips) without it. Only the disposable service database is touched,
    # after migrating and before the API reads its flags.
    workflow = yaml.safe_load((WORKFLOWS / "sharing-portability-browser-gate.yml").read_text())
    steps = workflow["jobs"]["browser"]["steps"]
    names = [step.get("name") for step in steps]
    enable = names.index("Enable the hub builder on the disposable database")
    assert (
        names.index("Migrate disposable PostgreSQL")
        < enable
        < names.index("Start disposable stack")
    )
    step = steps[enable]
    assert step["if"] == "steps.scope.outputs.run == 'true'"
    assert "-h 127.0.0.1" in step["run"] and "key = 'hub_builder'" in step["run"]


def test_sharing_browser_cross_origin_login_keeps_session_cookies():
    from urllib.parse import urlsplit

    workflow = yaml.safe_load((WORKFLOWS / "sharing-portability-browser-gate.yml").read_text())
    env = workflow["jobs"]["browser"]["env"]
    spa = urlsplit(env["E2E_BASE_URL"])
    api = urlsplit(env["VITE_API_URL"])
    assert env["E2E_API_URL"] == env["VITE_API_URL"]
    assert env["E2E_BASE_URL"] in json.loads(env["DM_CORS_ORIGINS"])
    if (spa.scheme, spa.netloc) != (api.scheme, api.netloc):
        # The browser transport defaults to same-origin, which drops cookies across ports.
        assert env.get("VITE_BROWSER_CREDENTIALS") == "include"


def test_sharing_browser_gate_env_passes_startup_validation(monkeypatch):
    # The gate runs a self-hosted api. Settings.validate_for_production() runs in the lifespan; a
    # refusal leaves the stack never answering /health/ready, and the job fails 60 s later with
    # no api log.
    from app.config import Settings

    workflow = yaml.safe_load((WORKFLOWS / "sharing-portability-browser-gate.yml").read_text())
    for key, value in workflow["jobs"]["browser"]["env"].items():
        if key.startswith("DM_"):
            monkeypatch.setenv(key, str(value))
    settings = Settings(_env_file=None)
    assert settings.deployment_kind == "self_hosted"
    # The built web client uses the cookie browser transport; `prepare` answers it 503
    # session_not_enabled, so no browser can sign in (the specs time out on the first dialog).
    assert settings.session_mode == "enforce"
    settings.validate_for_production()


def test_sharing_browser_scope_and_safe_runtime(tmp_path):
    workflow = yaml.safe_load((WORKFLOWS / "sharing-portability-browser-gate.yml").read_text())
    job = workflow["jobs"]["browser"]
    assert "if" not in job
    assert ci_caller("sharing-portability-browser-gate.yml")["if"] == DRAFT_SKIP
    assert workflow["permissions"] == {"contents": "read"}
    assert all("@sha256:" in service["image"] for service in job["services"].values())
    steps = job["steps"]
    scope = next(step for step in steps if step.get("id") == "scope")
    for step in steps:
        if "uses" in step:
            assert re.search(r"@[a-f0-9]{40}$", step["uses"]), step["uses"]
    after = steps[steps.index(scope) + 1 :]
    assert all(
        step.get("if")
        in (
            "steps.scope.outputs.run == 'true'",
            "always() && steps.scope.outputs.run == 'true'",
        )
        for step in after
    )
    cleanup = next(step for step in steps if step.get("name") == "Stop disposable stack")
    assert cleanup["if"] == "always() && steps.scope.outputs.run == 'true'"
    scripts = "\n".join(step.get("run", "") for step in steps)
    assert "/health/ready" in scripts and "--no-access-log --no-proxy-headers" in scripts
    assert "uv sync --locked" in scripts
    assert "npm --prefix shared ci" in scripts and "npm --prefix web ci" in scripts
    assert "npm run build:shared" in scripts
    assert job["env"]["DM_DEPLOYMENT_KIND"] == "self_hosted"
    assert job["env"]["DM_ARCHIVE_IMPORT_ENABLED"] == "false"
    artifacts, traces = (
        step for step in steps if step.get("uses", "").startswith("actions/upload-artifact@")
    )
    assert artifacts["with"]["path"].splitlines() == [
        "web/e2e/portability-artifacts/your-data-390.png",
        "web/e2e/portability-artifacts/portability-plan-390.png",
        "web/e2e/portability-artifacts/portability-plan-840.png",
    ]
    # Only a failed test's trace (retain-on-failure), kept briefly; nothing else in test-results.
    assert traces["with"]["path"] == "web/e2e/test-results/**/trace.zip"
    assert traces["with"]["retention-days"] == 3
    paths = [
        "app/api/units.py",
        "app/api/data.py",
        "app/export/portable.py",
        "shared/src/help/content/backup-export.tsx",
        "web/src/pages/DataExportPage.tsx",
        "web/e2e/package-lock.json",
        "web/package-lock.json",
        "shared/package-lock.json",
        "uv.lock",
        "pyproject.toml",
        "package-lock.json",
        ".github/workflows/sharing-portability-browser-gate.yml",
    ]
    # The extension tree, when this checkout has one, is in scope too.
    extension = load_extension_env.load()
    if extension["DM_EXTENSION_DIR"]:
        paths.append(f"{extension['DM_EXTENSION_DIR']}/backend/service.py")
    cases = [(path, "pull_request", False, "true") for path in paths] + [
        ("android/README.md", "pull_request", False, "false"),
        ("notes/unrelated.md", "pull_request", False, "false"),
        ("", "pull_request", True, "true"),
        ("notes/unrelated.md", "workflow_dispatch", False, "true"),
    ]
    for changed, event, diff_fails, expected in cases:
        output = tmp_path / "output"
        output.write_text("")
        git = "git() { return 1; }\n" if diff_fails else 'git() { printf "%s\\n" "$CHANGED"; }\n'
        result = subprocess.run(  # noqa: S603 — trusted workflow, inert git stand-in
            ["bash", "-c", git + scope["run"]],  # noqa: S607
            env={
                **os.environ,
                "CHANGED": changed,
                "EVENT": event,
                "BASE": "master",
                "GITHUB_OUTPUT": str(output),
                "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
            },
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        assert output.read_text().splitlines() == [f"run={expected}"], changed


@pytest.mark.parametrize(
    ("filename", "job"),
    [("backend.yml", "scope"), ("android.yml", "android"), ("viewer-gate.yml", "viewer")],
)
def test_decimal_guard_runs_before_scope_and_setup(filename, job):
    steps = yaml.safe_load((WORKFLOWS / filename).read_text())["jobs"][job]["steps"]
    guard = next(
        (step for step in steps if step.get("run") == "python3 scripts/check_decimal_inputs.py"),
        None,
    )
    assert guard is not None
    assert "if" not in guard and "continue-on-error" not in guard
    assert steps.index(guard) < next(i for i, step in enumerate(steps) if step.get("id") == "scope")
    assert not any(
        any(tool in step.get("run", "") for tool in ("pip install", "uv sync", "npm ci"))
        for step in steps[: steps.index(guard)]
    )


def test_web_job_runs_npm_steps_only_after_setup_node():
    # An `npm run` step before setup-node passes only where a runner happens to ship Node, and
    # fails elsewhere with "npm: command not found" (exit 127).
    steps = yaml.safe_load((WORKFLOWS / "web.yml").read_text())["jobs"]["web"]["steps"]
    node = next(
        i
        for i, step in enumerate(steps)
        if str(step.get("uses", "")).startswith("actions/setup-node@")
    )
    early = [step for step in steps[:node] if "npm" in step.get("run", "")]
    assert early == []


def test_web_job_enforces_decimal_boundary_before_build():
    root = WORKFLOWS.parents[1]
    assert (
        json.loads((root / "web/package.json").read_text())["scripts"].get("lint:decimal")
        == "python3 ../scripts/check_decimal_inputs.py"
    )
    steps = yaml.safe_load((WORKFLOWS / "web.yml").read_text())["jobs"]["web"]["steps"]
    guard = next((step for step in steps if step.get("run") == "npm run lint:decimal"), None)
    assert guard is not None and guard.get("working-directory") == "web"
    assert "if" not in guard and "continue-on-error" not in guard
    assert not any("npm ci" in step.get("run", "") for step in steps[: steps.index(guard)])


def test_ios_scope_covers_every_repository_file_the_xctests_read() -> None:
    """A change to a file an XCTest compares against must run the iOS lanes, or its drift goes unseen."""
    import re

    root = WORKFLOWS.parent.parent
    read = set()
    for source in (root / "ios" / "DossierMDTests").glob("*.swift"):
        read |= set(
            re.findall(
                r'"((?:app|web|android|shared|scripts|tests|viewer)/[A-Za-z0-9_./-]+)"',
                source.read_text(),
            )
        )
    assert read, "the scan found no repository reads at all"
    jobs = yaml.safe_load((WORKFLOWS / "ios-tests.yml").read_text())["jobs"]
    scope = next(step for step in jobs["unit-tests"]["steps"] if step.get("id") == "scope")
    (line,) = [
        line.strip() for line in scope["run"].splitlines() if line.strip().startswith("pattern=")
    ]
    pattern = line.removeprefix("pattern='").removesuffix("'")
    assert [path for path in sorted(read) if not re.search(pattern, path)] == []
