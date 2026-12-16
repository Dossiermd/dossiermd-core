"""The path-scoped CI gates must not decide with `printf ... | grep -q`.

Every pre-merge gate skips itself when the pull request cannot affect it. That decision
was written as::

    if printf '%s\\n' "$changed" | grep -qE '<pattern>'; then

which is wrong under `set -o pipefail`: `grep -q` exits on its FIRST match and closes the
pipe, `printf` then fails with EPIPE, and pipefail makes the whole pipeline non-zero. The
`if` therefore takes the *else* branch and skips — precisely when there ARE matching files
and the list is long enough that printf is still writing. It is a race on buffer size, so
the same pull request skipped on one head and ran the full job on the next, and a skipped
gate reports success having tested nothing.

Observed on a pull request of 1571 changed files: the Android gate reported success in 12 s with
"no Android-relevant files in this pull request", and the backend gate did the same on the
following head after running for 22 minutes on the one before.

A here-string (`grep -qE '<pattern>' <<<"$changed"`) has no pipe and so cannot SIGPIPE.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import load_extension_env
from tests.edition import extension_tests

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"

# A newline-joined LIST piped into a quiet grep. Two halves matter:
#   * `printf '%s\n'` — a list. `printf '%s'` writes one short token that fits in the pipe
#     buffer whole, so printf finishes before grep can quit and EPIPE is unreachable
#     (a workflow that validates a single ref or key that way is safe).
#   * `grep -q` — the quiet form alone exits early. Without -q grep drains its input.
UNSAFE = re.compile(r"""printf\s+['"]%s\\n['"][^|]*\|\s*grep\s+-[A-Za-z]*q""")


def _workflow_files() -> list[Path]:
    return sorted(WORKFLOWS.glob("*.yml")) + sorted(WORKFLOWS.glob("*.yaml"))


def test_workflows_exist() -> None:
    # Guard the guard: a bad path would make the scan below vacuously green.
    assert _workflow_files(), f"no workflow files found under {WORKFLOWS}"


@pytest.mark.parametrize("workflow", ["backend.yml", "android.yml", "viewer-gate.yml"])
@pytest.mark.parametrize(
    "path",
    [
        "scripts/check_patient_formatting.py",
        "tests/test_patient_formatting_gate.py",
        "tests/fixtures/account_format_v1.json",
        "app/data/country_formats.v1.json",
        "web/src/lib/countryFormats.ts",
        "shared/src/components/input.tsx",
        "viewer/src/data/report.ts",
        "android/app/src/main/java/com/dossiermd/ui/DateFormat.kt",
        "android/wear/src/release/kotlin/com/dossiermd/Clock.kt",
        "ios/DossierMD/UI/CountryFormats.swift",
        "ios/DossierMDWidgets/AgendaWidget.swift",
        "ios/DossierMDWidgetsShared/AccountFormat.swift",
    ],
)
def test_formatter_inputs_trigger_all_relevant_gate_scopes(workflow, path):
    source = (WORKFLOWS / workflow).read_text()
    predicate = re.findall(r"grep -qE '([^']+)'", source)[0]
    assert re.search(predicate, path), f"{workflow} skips formatting input {path}"


@pytest.mark.parametrize("path", _workflow_files(), ids=lambda p: p.name)
def test_no_printf_into_quiet_grep(path: Path) -> None:
    offenders = [
        f"{path.name}:{lineno}: {line.strip()}"
        for lineno, line in enumerate(path.read_text().splitlines(), start=1)
        # Comments discuss the hazard by name — the fixed gates cite it in the comment that
        # explains the here-string — so only real shell lines count.
        if not line.lstrip().startswith("#") and UNSAFE.search(line)
    ]
    assert not offenders, (
        "`printf ... | grep -q` under `pipefail` inverts on long input and silently skips "
        "the job while reporting success. Use a here-string instead:\n  " + "\n  ".join(offenders)
    )


# The hosted deployment's files that its tests read, named beside those tests.
try:
    _HOSTED_TEST_INPUTS = extension_tests("ci_inputs").BACKEND_TEST_INPUTS
    _HOSTED_INPUT_DIRS = extension_tests("ci_inputs").INPUT_DIRS
except ImportError:
    _HOSTED_TEST_INPUTS, _HOSTED_INPUT_DIRS = (), ()


def _known_backend_test_inputs(root: Path, tracked: set[str]) -> set[str]:
    # Check tracked path literals in reader tests, explicitly listed constructed
    # paths, and source/font scan folders. This does not discover every joined path.
    paths = {
        ".githooks/pre-commit",
        ".githooks/pre-push",
        *_HOSTED_TEST_INPUTS,
        *[
            f"integrations/home-assistant/custom_components/dossiermd/{name}"
            for name in (
                "const.py",
                "config_flow.py",
                "services.yaml",
                "manifest.json",
                "strings.json",
                "translations/en.json",
            )
        ],
        *[
            path
            for path in tracked
            if path.startswith(
                (".github/workflows/", "web/", "admin/", "viewer/", *_HOSTED_INPUT_DIRS)
            )
        ],
    } & tracked
    for filename in sorted(tracked):
        if not filename.startswith("tests/") or not filename.endswith(".py"):
            continue
        source = (root / filename).read_text()
        if not any(reader in source for reader in ("read_text(", "read_bytes(", "open(")):
            continue
        for node in ast.walk(ast.parse(source)):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value in tracked
            ):
                paths.add(node.value)
    return paths


def test_backend_scope_covers_known_test_inputs() -> None:
    script = (WORKFLOWS / "backend.yml").read_text()
    patterns = re.findall(r"grep -(?:q)?E '([^']+)'", script)
    assert len(patterns) == 3
    assert patterns[0] == patterns[1], "the backend decision and diagnostic must agree"
    root = WORKFLOWS.parents[1]
    try:
        result = subprocess.run(  # noqa: S603 — read-only tracked-file inventory
            ["git", "ls-files", "-z"],  # noqa: S607 — git from PATH
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        if os.environ.get("GITHUB_ACTIONS"):
            pytest.fail("backend scope inventory requires git on PATH")
        pytest.skip("backend scope inventory requires git on PATH")
    if result.returncode != 0:
        if os.environ.get("GITHUB_ACTIONS"):
            pytest.fail("backend scope inventory requires an available Git work tree")
        pytest.skip("backend scope inventory requires an available Git work tree")
    tracked = set(result.stdout.split("\0")) - {""}
    paths = _known_backend_test_inputs(root, tracked)
    assert paths, "the tracked-file inventory must not be empty"
    # An extension tree adds its own directory and the private paths it names
    # (scripts/load_extension_env.py), in a check of its own after the public pattern.
    extension = load_extension_env.load(root)
    alternation = "|".join(
        part
        for part in (
            extension["DM_EXTENSION_DIR"] and extension["DM_EXTENSION_DIR"] + "/",
            extension["DM_EXTENSION_CI_PATHS"],
        )
        if part
    )
    missed = sorted(
        path
        for path in paths
        if not re.search(patterns[0], path)
        and not (alternation and re.search(f"^({alternation})", path))
    )
    assert missed == [], f"known backend test inputs the scope misses: {missed}"


def test_backend_scope_inventory_ignores_untracked_paths(tmp_path):
    (tmp_path / "tests").mkdir()
    probe = tmp_path / "tests/test_probe.py"
    probe.write_text(
        'from pathlib import Path\nPath("report.md").read_text()\nPath("notes/guide.md").read_text()\n'
    )
    (tmp_path / "report.md").write_text("untracked local report")
    tracked = {"tests/test_probe.py", "notes/guide.md"}
    assert _known_backend_test_inputs(tmp_path, tracked) == {"notes/guide.md"}


@pytest.mark.parametrize(
    ("unavailable", "reason"),
    [("git", "requires git on PATH"), ("worktree", "requires an available Git work tree")],
)
def test_backend_inventory_skips_unavailable_git_or_worktree(monkeypatch, unavailable, reason):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)

    def inventory(*_args, **_kwargs):
        if unavailable == "git":
            raise FileNotFoundError("git is unavailable")
        return SimpleNamespace(returncode=128, stdout="", stderr="fatal: not a git repository")

    monkeypatch.setattr(subprocess, "run", inventory)
    with pytest.raises(pytest.skip.Exception, match=reason):
        test_backend_scope_covers_known_test_inputs()


@pytest.mark.parametrize("unavailable", ["git", "worktree"])
def test_backend_inventory_fails_in_ci_when_git_or_worktree_is_unavailable(
    monkeypatch, unavailable
):
    def inventory(*_args, **_kwargs):
        if unavailable == "git":
            raise FileNotFoundError("git is unavailable")
        return SimpleNamespace(returncode=128, stdout="", stderr="fatal: not a git repository")

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(subprocess, "run", inventory)
    with pytest.raises(pytest.fail.Exception, match="backend scope inventory requires"):
        try:
            test_backend_scope_covers_known_test_inputs()
        except pytest.skip.Exception as exc:
            raise AssertionError("CI must fail, not skip the scope guard") from exc


@pytest.mark.parametrize("workflow", ["backend-gate.yml", "android-gate.yml", "viewer-gate.yml"])
@pytest.mark.parametrize(
    "path",
    [
        "web/src/components/NewForm.tsx",
        "android/app/src/main/java/com/dossiermd/ui/NewForm.kt",
        "ios/DossierMD/Screens/NewForm.swift",
        "scripts/check_decimal_inputs.py",
        "scripts/decimal_input_exceptions.json",
    ],
)
def test_decimal_inputs_cannot_skip_the_pr_guard(workflow, path):
    import yaml

    definition = yaml.safe_load((WORKFLOWS / workflow).read_text())
    trigger = definition[True]["pull_request"]
    assert not ({"paths", "paths-ignore"} & trigger.keys()), path
    name = {
        "backend-gate.yml": "backend",
        "android-gate.yml": "android",
        "viewer-gate.yml": "viewer",
    }[workflow]
    for job in [definition["jobs"][name]]:
        assert (
            job["if"] == "github.event_name != 'pull_request' || !github.event.pull_request.draft"
        )
        if "uses" in job:
            called = yaml.safe_load((WORKFLOWS.parents[1] / job["uses"]).read_text())
            steps = called["jobs"]["scope" if workflow == "backend-gate.yml" else "android"][
                "steps"
            ]
        else:
            steps = job["steps"]
        guard_index = next(
            i
            for i, step in enumerate(steps)
            if step.get("run") == "python3 scripts/check_decimal_inputs.py"
        )
        assert "if" not in steps[guard_index]
        assert guard_index < next(i for i, step in enumerate(steps) if step.get("id") == "scope")
