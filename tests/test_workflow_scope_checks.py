"""The CI workflow graph: which lanes run, what they wait for, and what the one required check needs.

Which lane a pull request needs is decided in scripts/ci_changes.py (tests/test_ci_changes.py). These
tests hold the workflows to that answer: a lane skips only when it says so, a lane that is called on
its own runs in full, and nothing drops out of ``CI passed`` unseen.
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

from scripts import ci_changes, load_extension_env
from tests.edition import extension_tests

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"

# A newline-joined LIST piped into a quiet grep. `grep -q` exits on its first match, `printf` still
# writing a long list then fails, and `pipefail` turns that into "no match": a lane once skipped a
# pull request of 1,571 files that way. A here-string has no pipe to break. (`printf '%s'` of one
# short token fits the pipe buffer whole, so it is safe.)
UNSAFE = re.compile(r"""printf\s+['"]%s\\n['"][^|]*\|\s*grep\s+-[A-Za-z]*q""")


def test_no_workflow_pipes_a_list_into_a_quiet_grep() -> None:
    files = sorted(WORKFLOWS.glob("*.yml")) + sorted(WORKFLOWS.glob("*.yaml"))
    assert files
    offenders = [
        f"{path.name}:{number}"
        for path in files
        for number, line in enumerate(path.read_text().splitlines(), start=1)
        if not line.lstrip().startswith("#") and UNSAFE.search(line)
    ]
    assert offenders == [], f"use a here-string instead: {offenders}"


@pytest.mark.parametrize(
    "command",
    ["python3 scripts/check_decimal_inputs.py", "python3 scripts/check_patient_formatting.py"],
)
def test_the_lint_lane_always_checks_the_client_input_boundaries(command: str) -> None:
    (job,) = yaml.safe_load((WORKFLOWS / "lint.yml").read_text())["jobs"].values()
    assert "if" not in job and "continue-on-error" not in job
    runs = [step.get("run") for step in job["steps"]]
    guard = job["steps"][runs.index(command)]
    assert "if" not in guard and "continue-on-error" not in guard
    # An extension tree's client files are checked too.
    assert runs.index("python3 scripts/load_extension_env.py") < runs.index(command)
    # Once is enough: no other lane repeats it.
    script = command.split()[1]
    assert [
        p.name for p in sorted(WORKFLOWS.glob("*.yml")) if f"run: {command}" in p.read_text()
    ] == ["lint.yml"], script


def _backend_jobs() -> dict:
    return yaml.safe_load((WORKFLOWS / "backend.yml").read_text())["jobs"]


def _step(job: dict, prefix: str) -> dict:
    return next(s for s in job["steps"] if s.get("name", "").startswith(prefix))


def test_backend_test_steps_take_the_subset_from_the_environment() -> None:
    jobs = _backend_jobs()
    for job, name in (("shard", "Tests + coverage"), ("checks", "Timing-sensitive tests")):
        step = _step(jobs[job], name)
        # Pull-request file names reach the shell only through the environment.
        assert step["env"]["TESTS"] == "${{ inputs.tests }}"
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
    assert "needs" not in shard and "if" not in shard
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
    assert lock["if"] == "${{ !cancelled() && inputs.locks }}"
    assert "continue-on-error" not in lock
    assert "python scripts/lock_python.py --check" in lock["run"]
    assert "pytest -q -m network tests/test_python_locks.py" in lock["run"]
    assert "-m 'not network and not timing'" in _step(_backend_jobs()["shard"], "Tests")["run"]


def test_tests_and_patch_coverage_run_after_lint_failures() -> None:
    jobs = _backend_jobs()
    # The shards never wait on lint; inside `checks`, every step after lint still runs.
    assert "needs" not in jobs["shard"]
    lint = _step(jobs["checks"], "Lint (ruff)")
    for step in jobs["checks"]["steps"][jobs["checks"]["steps"].index(lint) + 1 :]:
        assert "!cancelled()" in step["if"], step
    patch = _step(jobs["backend"], "Patch coverage")
    assert patch["if"] == "github.event_name == 'pull_request'"
    assert "continue-on-error" not in _step(jobs["shard"], "Tests + coverage")


@pytest.mark.parametrize(
    ("checks", "shards", "ok"),
    [
        ("success", "success", True),
        ("success", "failure", False),
        ("failure", "success", False),
        ("success", "skipped", False),
        ("skipped", "success", False),
        ("cancelled", "success", False),
    ],
)
def test_the_reported_backend_check_refuses_unless_every_job_succeeded(
    tmp_path, checks, shards, ok
) -> None:
    backend = _backend_jobs()["backend"]
    assert backend["name"] == "Backend (lint + types + tests + coverage)"
    assert backend["needs"] == ["checks", "shard"]
    assert backend["if"] == "${{ !cancelled() }}"
    refuse = backend["steps"][0]
    assert "if" not in refuse and refuse["env"]["SHARDS"] == "${{ needs.shard.result }}"
    result = subprocess.run(  # noqa: S603 — the workflow's own step script
        ["bash", "-c", refuse["run"]],  # noqa: S607
        env={
            **os.environ,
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
# The lanes that can skip, and the answer of scripts/ci_changes.py that skips each. The others run on
# every ready pull request.
SCOPED_LANES = {
    "backend": "backend",
    "android": "android",
    "ios": "ios",
    "ios-tests": "ios",
    "web": "web",
    "viewer": "viewer",
    "docs": "docs",
    "sharing-portability": "sharing",
    "web-browser": "app",
    "browser-session-policy": "app",
    "selfhost": "app",
}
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
        if answer := SCOPED_LANES.get(name):
            # The draft skip reaches it through `changes`, which a draft skips. Only the exact
            # answer 'false' skips it, so an answer that is missing runs it.
            assert job["needs"] == "changes", name
            assert job["if"] == f"needs.changes.outputs.{answer} != 'false'", name
        else:
            assert job["if"] == DRAFT_SKIP and "needs" not in job, name
        if name != "backend":
            assert "with" not in job, name


def test_a_job_whose_check_reads_the_extension_tree_loads_it_first() -> None:
    """Without the step these scripts pass over an extension's files and still succeed."""
    checks = (
        "check_android_dtos.py",
        "check_android_routes.py",
        "check_decimal_inputs.py",
        "check_patient_formatting.py",
    )
    found = set()
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for name, job in yaml.safe_load(path.read_text())["jobs"].items():
            runs = [step.get("run") or "" for step in job.get("steps", [])]
            for index, run in enumerate(runs):
                if used := {check for check in checks if check in run}:
                    found |= used
                    loaded = "python3 scripts/load_extension_env.py" in runs[:index]
                    assert loaded, f"{path.name} {name}: {used}"
    assert found == set(checks)


def test_the_changes_job_passes_on_every_answer_of_the_script() -> None:
    jobs = yaml.safe_load((WORKFLOWS / "ci.yml").read_text())["jobs"]
    changes = jobs["changes"]
    checkout, load, decide = changes["steps"]
    assert checkout["with"] == {"persist-credentials": False, "fetch-depth": 0}
    assert load["run"] == "python3 scripts/load_extension_env.py"
    assert decide["id"] == "lanes" and "continue-on-error" not in decide
    assert "if" not in decide and "if" not in load
    assert decide["env"] == {
        "EVENT": "${{ github.event_name }}",
        "BASE": "${{ github.base_ref }}",
    }
    # `pipefail`, so a script that fails fails the job, and with it `CI passed`.
    assert decide["run"].splitlines() == [
        "set -euo pipefail",
        'python3 -m scripts.ci_changes | tee -a "$GITHUB_OUTPUT"',
    ]
    answers = ci_changes.decide(None, {})
    assert changes["outputs"] == {
        name: f"${{{{ steps.lanes.outputs.{name} }}}}" for name in answers
    }
    assert set(SCOPED_LANES.values()) | {"backend_locks", "backend_tests"} == set(answers)
    assert jobs["backend"]["with"] == {
        "tests": "${{ needs.changes.outputs.backend_tests }}",
        "locks": "${{ needs.changes.outputs.backend_locks != 'false' }}",
    }


def test_a_lane_called_on_its_own_runs_in_full() -> None:
    for lane in SCOPED_LANES:
        workflow = yaml.safe_load((WORKFLOWS / CI_LANES[lane]).read_text())
        inputs = (workflow[True]["workflow_call"] or {}).get("inputs", {})
        if lane == "backend":
            assert {name: spec["default"] for name, spec in inputs.items()} == {
                "tests": "",
                "locks": True,
            }
        else:
            assert inputs == {}, lane
        text = (WORKFLOWS / CI_LANES[lane]).read_text()
        assert "git diff --name-only" not in text and "outputs.run" not in text, lane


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
    # No path filter: the job is seconds long.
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
        assert "if" not in step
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
    assert "if" not in step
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


def test_sharing_browser_safe_runtime():
    workflow = yaml.safe_load((WORKFLOWS / "sharing-portability-browser-gate.yml").read_text())
    job = workflow["jobs"]["browser"]
    assert "if" not in job
    assert workflow["permissions"] == {"contents": "read"}
    assert all("@sha256:" in service["image"] for service in job["services"].values())
    steps = job["steps"]
    for step in steps:
        if "uses" in step:
            assert re.search(r"@[a-f0-9]{40}$", step["uses"]), step["uses"]
    assert {step.get("if") for step in steps} == {None, "always()"}
    cleanup = next(step for step in steps if step.get("name") == "Stop disposable stack")
    assert cleanup["if"] == "always()"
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
