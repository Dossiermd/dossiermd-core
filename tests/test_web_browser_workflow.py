"""The built-browser accessibility runner is a blocking, SHA-pinned gate."""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def workflow(name):
    loader = yaml.BaseLoader((ROOT / ".github/workflows" / name).read_text())
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def test_ready_pr_requires_the_same_built_browser_runner_as_ci():
    gate = workflow("ci.yml")
    assert gate["on"]["pull_request"]["types"] == [
        "opened",
        "synchronize",
        "reopened",
        "ready_for_review",
    ]
    assert "paths" not in gate["on"]["pull_request"]
    caller = gate["jobs"]["web-browser"]
    # Skipped only for a draft (through `changes`) or a change the app never runs
    # (scripts/ci_changes.py, pinned by tests/test_ci_changes.py).
    assert caller["needs"] == "changes"
    assert caller["if"] == "needs.changes.outputs.app != 'false'"
    assert "!github.event.pull_request.draft" in gate["jobs"]["changes"]["if"]
    runner = "./.github/workflows/web-browser.yml"
    assert caller["uses"] == runner
    built = workflow("web-browser.yml")
    assert "workflow_call" in built["on"]
    job = built["jobs"]["browser"]
    assert job["name"] == "Web built browser"
    assert "if" not in job
    assert "continue-on-error" not in job
    assert any(
        step.get("run") == "bash .github/scripts/web-browser-gate.sh" for step in job["steps"]
    )
    for step in job["steps"]:
        assert "continue-on-error" not in step
        if "uses" in step:
            assert re.fullmatch(r"[^@]+@[0-9a-f]{40}", step["uses"])


def test_browser_runner_keeps_focus_geometry_and_cleanup_in_the_blocking_path():
    script = (ROOT / ".github/scripts/web-browser-gate.sh").read_text()
    for suite in [
        "quick-add-reading",
        "quick-add-dose",
        "accessibility-appearance",
        "shared-consumers",
        "measurement-back-entry",
        "family-history-context",
        "empty-state",
        "schedule",
        "measurements",
        "create-form-retry",
    ]:
        assert f"tests/{suite}.spec.ts" in script
    assert "set -euo pipefail" in script
    assert "trap cleanup EXIT" in script
    assert "down --volumes --remove-orphans" in script
    assert "npm run dev" not in script
    assert "--strictPort" in script


def test_uploaded_failure_artifacts_never_hold_a_trace():
    # A Playwright trace records fill() values (operator and patient passwords) and cookies,
    # and web-browser.yml uploads test-results/ on failure. Every run disables the trace.
    script = (ROOT / ".github/scripts/web-browser-gate.sh").read_text()
    runs = [line for line in script.splitlines() if "npx playwright test" in line]
    # Three runs: shared-consumers runs on its own, first, while the operator code is fresh.
    assert len(runs) == 3
    for line in runs:
        assert "--trace=off" in line, line


def test_browser_runner_provisions_the_operator_through_private_files():
    # Create-admin takes the password from a private file (never argv or the
    # environment) and writes a one-use passkey enrollment code to a NEW private file.
    script = (ROOT / ".github/scripts/web-browser-gate.sh").read_text()
    assert "DM_ADMIN_PASSWORD" not in script
    assert "python -m app.cli create-admin" in script
    assert '--password-file "$dir/password"' in script
    assert '--enrollment-file "$dir/enrollment"' in script
    assert "umask 077" in script
    assert "export E2E_ADMIN_ENROLLMENT_CODE" in script
    assert script.index('mask "$E2E_ADMIN_ENROLLMENT_CODE"') < script.index(
        "export E2E_ADMIN_ENROLLMENT_CODE"
    )
    assert script.index("export E2E_ADMIN_PASSWORD") < script.index('"${compose[@]}" up')


def test_a_failed_browser_run_prints_the_server_logs_before_removing_the_stack():
    script = (ROOT / ".github/scripts/web-browser-gate.sh").read_text()
    logs = script.index('"${compose[@]}" logs --no-color --tail 200 api kms')
    assert logs < script.index('"${compose[@]}" down --volumes')


def test_the_operator_files_land_on_the_writable_scratch_volume():
    # read_only makes $HOME unwritable inside the api container; /tmp is its volume.
    script = (ROOT / ".github/scripts/web-browser-gate.sh").read_text()
    assert 'dir="$(mktemp -d /tmp/browser-gate-operator.XXXXXX)"' in script
    assert 'mkdir "$dir"' not in script


@pytest.mark.parametrize(
    "script", [".github/scripts/web-browser-gate.sh", ".github/scripts/clinical-browser-gate.sh"]
)
def test_no_browser_gate_writes_under_home_inside_a_read_only_container(script):
    assert "$HOME" not in (ROOT / script).read_text()


@pytest.mark.parametrize(
    ("script", "clients", "api"),
    [
        (".github/scripts/web-browser-gate.sh", ("web", "admin"), "http://localhost:7400"),
        (".github/scripts/clinical-browser-gate.sh", ("web",), "http://localhost:27400"),
    ],
)
def test_browser_runners_keep_the_full_build_checks_then_serve_a_cross_origin_build(
    script, clients, api
):
    # `npm run build` is the edge image's build: help-serving check, contrast, tsc --noEmit, vite
    # and deploy/edge/browser-policy.mjs. The policy step approves only the reviewed same-origin
    # /api, so it cannot take this gate's cross-origin API. The runner therefore runs the full
    # build first (pull requests keep every check) and then a cross-origin `vite build` over the
    # same dist, which is the build the preview serves.
    lines = (ROOT / script).read_text().splitlines()
    for client in clients:
        full = [i for i, line in enumerate(lines) if line == f"npm --prefix {client} run build"]
        cross = [
            i
            for i, line in enumerate(lines)
            if line == f"(cd {client} && VITE_API_URL={api} VITE_BROWSER_CREDENTIALS=include "
            "npm exec -- vite build)"
        ]
        assert len(full) == 1 and len(cross) == 1, (script, client)
        # `npm --prefix X exec` keeps the caller's cwd (the repo root), where vite resolves no
        # index.html ([UNRESOLVED_ENTRY]); the build must run inside the client directory.
        assert not any(
            f"npm --prefix {client} exec" in line and not line.lstrip().startswith("#")
            for line in lines
        ), (script, client)
        assert full[0] < cross[0]
        # A cross-origin API never reaches the full, policy-checked build.
        assert not any(
            "VITE_API_URL" in line and f"npm --prefix {client} run build" in line for line in lines
        )
    preview = [i for i, line in enumerate(lines) if "run preview" in line]
    assert preview and max(i for i, line in enumerate(lines) if "exec -- vite build" in line) < min(
        preview
    )


def test_browser_compose_runs_the_api_in_enforce_session_mode():
    # The built clients sign in through the cookie browser transport, which `prepare` (the
    # compose default) answers 503 session_not_enabled.
    override = yaml.safe_load((ROOT / "web/e2e/docker-compose.ci.yml").read_text())
    assert override["x-ci-env"]["DM_SESSION_MODE"] == "enforce"


@pytest.mark.parametrize(
    "script", [".github/scripts/web-browser-gate.sh", ".github/scripts/clinical-browser-gate.sh"]
)
def test_browser_runners_start_the_worker_only_after_migrating(script):
    # The worker's startup hook (resume_restore_replays) reads `restore_replays`, a table only
    # Alembic creates; without it the worker exits and the runner sees "worker is not running".
    lines = (ROOT / script).read_text().splitlines()
    up = [line for line in lines if '"${compose[@]}" up ' in line]
    assert all("worker" not in line or line.endswith(" worker") for line in up), up
    assert not any(line.endswith("api worker") for line in up)
    migrate = next(i for i, line in enumerate(lines) if line.endswith("python -m app.cli migrate"))
    worker = next(i for i, line in enumerate(lines) if line.endswith("--wait-timeout 180 worker"))
    assert migrate < worker


@pytest.mark.parametrize("script", ["web-browser-gate.sh", "clinical-browser-gate.sh"])
def test_the_disposable_env_holds_every_variable_compose_requires(script):
    """Compose refuses to start a stack whose .env lacks a `${NAME:?...}` variable."""
    required = set(re.findall(r"\$\{(\w+):\?", (ROOT / "docker-compose.yml").read_text()))
    assert required
    text = (ROOT / ".github/scripts" / script).read_text()
    written = set(re.findall(r"printf '(\w+)=", text))
    loop = re.search(r"for name in ([\w ]+); do", text)
    assert loop
    written |= set(loop.group(1).split())
    assert required <= written, sorted(required - written)
