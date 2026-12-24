"""scripts/ci_changes.py decides which CI lanes a pull request needs.

A lane that is wrongly skipped lets a broken change merge, so these tests hold the table to what
each lane reads, and every unclear case to "run in full".
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import ci_changes, load_extension_env, select_backend_tests
from scripts.ci_changes import LANES, decide
from tests.edition import extension_tests

ROOT = Path(__file__).resolve().parents[1]
CORE = dict.fromkeys(load_extension_env.KEYS, "")
FULL = {
    **dict.fromkeys(("app", *LANES, "backend_locks"), "true"),
    "backend_tests": "",
}


READER = "tests/test_select_backend_tests.py"
REAL_READERS = select_backend_tests.readers


@pytest.fixture(autouse=True)
def one_known_reader(monkeypatch):
    """Finding the tests that read a file scans every test file, about a second each time, and has
    its own suite (READER). The lane table only needs to know that some test does."""
    monkeypatch.setattr(select_backend_tests, "readers", lambda _pattern, _root: [READER])


def lanes(changed: list[str], env: dict[str, str] = CORE) -> dict[str, str]:
    return decide(changed, env)


def on(changed: list[str]) -> set[str]:
    return {name for name in (*LANES, "app", "backend_locks") if lanes(changed)[name] == "true"}


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        (["app/main.py"], {"backend", "docs", "sharing", "app"}),
        (["app/api/auth.py"], {"backend", "docs", "sharing", "web", "app"}),
        (["migrations/versions/0001_baseline.py"], {"backend", "docs", "sharing", "app"}),
        (
            ["web/src/lib/sleep.ts"],
            {"android", "backend", "docs", "sharing", "viewer", "web", "app"},
        ),
        (["web/package-lock.json"], {"backend", "sharing", "viewer", "web", "app"}),
        (
            ["shared/src/index.ts"],
            {"android", "backend", "docs", "sharing", "viewer", "web", "app"},
        ),
        (["viewer/src/App.tsx"], {"android", "backend", "docs", "viewer", "web", "app"}),
        (
            ["app/export/viewer_assets/app.js"],
            {"backend", "docs", "sharing", "viewer", "web", "app"},
        ),
        (["admin/src/App.tsx"], {"backend", "docs", "web", "app"}),
        (
            ["android/app/src/main/java/com/dossiermd/ui/SleepScreen.kt"],
            {"android", "backend", "docs", "web"},
        ),
        (["android/app/build.gradle.kts"], {"android", "backend", "docs"}),
        (
            ["android/app/src/main/java/com/dossiermd/ui/StaysChooser.kt"],
            {"android", "backend", "docs", "ios", "web"},
        ),
        (["ios/DossierMD/UI/DialogSheet.swift"], {"android", "backend", "docs", "ios", "web"}),
        (["ios/project.yml"], {"backend", "docs", "ios", "web"}),
        (["shared/tno-pins.json"], {"backend", "docs", "ios", "sharing", "viewer", "web", "app"}),
        (
            ["shared/dossiermd-unlock.html"],
            {"android", "backend", "docs", "ios", "sharing", "viewer", "web", "app"},
        ),
        (["NOTICE"], {"backend", "ios", "app"}),
        (["scripts/ios_test_report.py"], {"android", "backend", "docs", "ios", "web", "app"}),
        # The shared twin fixtures: every client's tests read them.
        (
            ["tests/fixtures/account_format_v1.json"],
            {"android", "backend", "docs", "ios", "viewer", "web", "app"},
        ),
        (["openapi.json"], {"android", "backend", "docs", "ios", "web", "app"}),
        (["uv.lock"], {"backend", "backend_locks", "sharing", "app"}),
        (["Dockerfile"], {"backend", "backend_locks", "docs", "app"}),
        (["package-lock.json"], {"backend", "sharing", "viewer", "web", "app"}),
        ([".github/workflows/viewer-gate.yml"], {"backend", "viewer", "app"}),
        ([".github/workflows/docs-gate.yml"], {"backend", "docs", "app"}),
        ([".github/workflows/android.yml"], {"android", "backend", "app"}),
        ([".github/workflows/ios.yml"], {"backend", "ios"}),
        ([".github/workflows/ios-tests.yml"], {"backend", "ios"}),
        ([".github/workflows/web.yml"], {"backend", "web", "app"}),
        ([".github/workflows/sharing-portability-browser-gate.yml"], {"backend", "sharing", "app"}),
        ([".github/workflows/backend.yml"], {"backend", "backend_locks", "app"}),
        (["sha-local-artifact"], {"backend", "app"}),
        # A new top-level folder: the docs lane's C4 model must place it.
        (["new-folder/file.txt"], {"docs", "app"}),
        (["examples/unrelated.tf"], {"app"}),
        (["devdocs/docs/index.md"], {"docs"}),
        (["integrations/unrelated.py"], {"docs", "app"}),
        (["NOTES.md"], set()),
    ],
    ids=lambda value: value[0] if isinstance(value, list) else "",
)
def test_a_change_runs_exactly_the_lanes_that_read_it(changed, expected):
    assert on(changed) == expected


def test_lanes_add_up_over_a_pull_request():
    long = [f"devdocs/docs/page-{n}.md" for n in range(4000)]
    assert on([*long, "ios/project.yml", *long]) == {"backend", "docs", "ios", "web"}


@pytest.mark.parametrize(
    "changed",
    [
        None,
        [],
        [".github/workflows/ci.yml"],
        ["README.md", "scripts/ci_changes.py"],
        ["scripts/load_extension_env.py"],
        ["scripts/select_backend_tests.py"],
        # Its DM_EXTENSION_CLIENT_ROOTS could call app/ client code and skip the security lane.
        ["plugin/extension.env", "app/main.py"],
    ],
)
def test_an_unknown_list_or_a_change_to_the_decision_itself_runs_everything(changed):
    assert decide(changed, CORE) == FULL


@pytest.mark.parametrize(
    "path",
    [
        "uv.lock",
        "pyproject.toml",
        "ai/pyproject.toml",
        "kms/pyproject.toml",
        "scripts/sast/pyproject.toml",
        "scripts/sast/uv.lock",
        "scripts/lock_python.py",
        "Dockerfile",
        "ai/Dockerfile",
        "Dockerfile.dev",
        "new-folder/Dockerfile",
        "tests/test_python_locks.py",
        ".github/workflows/backend.yml",
    ],
)
def test_a_dependency_input_checks_the_locks_and_runs_the_whole_suite(path):
    answers = lanes([path, "web/src/lib/sleep.ts"])
    assert (answers["backend"], answers["backend_locks"]) == ("true", "true")
    assert answers["backend_tests"] == ""


@pytest.mark.parametrize(
    "changed",
    [
        ["web/src/lib/sleep.ts"],
        ["android/app/src/main/java/com/dossiermd/ui/SleepScreen.kt", "guides/ISSUE_GUIDE.md"],
        # A CI-only change runs the tests that read CI files.
        [".github/workflows/security.yml", ".github/scripts/cla.cjs"],
    ],
)
def test_a_client_only_change_runs_the_tests_that_read_clients(changed, monkeypatch):
    monkeypatch.setattr(select_backend_tests, "readers", REAL_READERS)
    answers = lanes(changed)
    assert answers["backend"] == "true" and answers["backend_locks"] == "false"
    tests = answers["backend_tests"].split(" ")
    assert READER in tests
    # Names from the pull request reach a shell: only plain test paths get through.
    assert all(re.fullmatch(r"tests/[A-Za-z0-9_/]+\.py", test) for test in tests)


def test_a_client_only_change_that_no_test_reads_skips_the_backend(monkeypatch):
    monkeypatch.setattr(ci_changes, "select", lambda _changed: [])
    answers = lanes(["web/src/lib/sleep.ts"])
    assert (answers["backend"], answers["backend_tests"]) == ("false", "")


@pytest.mark.parametrize(
    "changed",
    [
        ["devdocs/docs/page.md"],
        ["devdocs/src/components/playground/Lab.tsx", "README.md"],
        ["android/app/src/main/java/com/dossiermd/ui/SleepScreen.kt"],
        ["ios/DossierMD/Screens/SleepScreen.swift", "app/CLAUDE.md"],
        [".github/workflows/sast.yml", ".github/scripts/cla.cjs", ".github/scripts/cla.test.cjs"],
        [".github/ISSUE_TEMPLATE/feature.md"],
    ],
)
def test_a_change_the_app_never_runs_skips_the_browser_lanes(changed):
    assert lanes(changed)["app"] == "false"


@pytest.mark.parametrize(
    "changed",
    [
        ["docker-compose.yml"],
        ["LICENSE"],
        # The lanes' own definitions and runners.
        [".github/workflows/web-browser.yml"],
        [".github/workflows/browser-session-policy.yml"],
        [".github/scripts/web-browser-gate.sh"],
        # One app file among inert ones runs everything.
        ["README.md", "devdocs/docs/index.md", "app/api/auth.py"],
        # Not a prefix match on a look-alike folder.
        ["android-tools/x.py"],
        ["devdocs.py"],
    ],
)
def test_anything_else_runs_the_browser_lanes(changed):
    assert lanes(changed)["app"] == "true"


def test_an_extension_tree_adds_its_own_paths():
    env = {**CORE, "DM_EXTENSION_DIR": "plugin", "DM_EXTENSION_CI_PATHS": r"infra/|notes\.txt$"}
    assert lanes(["plugin/x.py"], env)["backend"] == "true"
    assert lanes(["infra/x.tf"], env)["backend"] == "true"
    assert lanes(["notes.txt"], env)["backend"] == "true"
    assert lanes(["plugin/openapi.json"], env)["android"] == "true"
    assert lanes(["plugin/operator/main/Page.kt"], env)["android"] == "true"
    assert lanes(["plugin/backend/service.py"], env)["sharing"] == "true"
    for name in ("in", "txt"):
        path = f"plugin/backend/requirements-extension.{name}"
        assert lanes([path], env)["backend_locks"] == "true"
    for path in ("plugin/x.py", "infra/x.tf", "notes.txt"):
        assert lanes([path])["backend"] == "false"


# Files that a client's tests name by path in code. A change to one must run that client's lane.
# Comments name many more (the twin on another client), which no test opens.
CLIENT_TESTS = {
    "android": ("android", (".kt", ".kts")),
    "ios": ("ios/DossierMDTests", (".swift",)),
    "viewer": ("viewer", (".ts", ".tsx", ".mjs")),
    "web": ("web/src", (".ts", ".tsx")),
}
COMMENT = re.compile(r"^\s*(?://|/?\*).*$", re.MULTILINE)
REPOSITORY_FILE = re.compile(
    r"""["'](?:\.{1,2}/)*"""
    r"""((?:android|ios|app|admin|viewer|shared|tests|web|scripts)/[\w./-]+\.\w+|openapi\.json)["']"""
)


@pytest.mark.parametrize("lane", CLIENT_TESTS)
def test_a_client_lane_covers_every_file_its_tests_name(lane):
    folder, suffixes = CLIENT_TESTS[lane]
    named = {
        path
        for source in (ROOT / folder).rglob("*")
        if source.suffix in suffixes
        and re.search(r"test", source.as_posix(), re.IGNORECASE)
        and not {"node_modules", "build"} & set(source.parts)
        for path in REPOSITORY_FILE.findall(
            COMMENT.sub("", source.read_text(encoding="utf-8", errors="replace"))
        )
        if (ROOT / path).is_file()
    }
    assert named, "the scan found nothing"
    assert sorted(path for path in named if not ci_changes.touches(LANES[lane], [path])) == []


@pytest.mark.parametrize(
    "folder", ["android/app/src/test", "ios/DossierMDTests", "viewer", "web/src"]
)
def test_a_changed_client_test_runs_the_scan_above(folder):
    answers = lanes([f"{folder}/NewTest.swift"])
    assert answers["backend"] == "true"


def test_the_web_lane_covers_the_folders_the_create_form_audit_walks():
    audit = (ROOT / "web/src/test/formWriteCoverage.ts").read_text()
    walked = re.search(r"for \(const dir of \[(.*?)\]\) \{\n", audit)
    assert walked
    audited = re.findall(r'"([^"]+)"', walked.group(1))
    assert {"web/src", "android/app/src/main", "ios/DossierMD", "app/api"} <= set(audited)
    for folder in audited:
        assert ci_changes.touches(LANES["web"], [f"{folder}/New.swift"]), folder


# The hosted deployment's files that its tests read, named beside those tests.
try:
    _HOSTED_TEST_INPUTS = extension_tests("ci_inputs").BACKEND_TEST_INPUTS
    _HOSTED_INPUT_DIRS = extension_tests("ci_inputs").INPUT_DIRS
except ImportError:
    _HOSTED_TEST_INPUTS, _HOSTED_INPUT_DIRS = (), ()


try:
    _HOSTED_SCOPE_SAMPLES = extension_tests("ci_inputs").SCOPE_SAMPLES
except ImportError:
    _HOSTED_SCOPE_SAMPLES = ()


@pytest.mark.parametrize("path", _HOSTED_SCOPE_SAMPLES)
def test_the_extension_trees_own_samples_run_the_whole_suite(path):
    answers = lanes([path], load_extension_env.load(ROOT))
    assert (answers["backend"], answers["backend_tests"]) == ("true", "")


def _known_backend_test_inputs(root: Path, tracked: set[str]) -> set[str]:
    # Check tracked path literals in reader tests, explicitly listed constructed
    # paths, and source/font scan folders. This does not discover every joined path.
    paths = {
        "scripts/hooks/ruff.sh",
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
    root = ROOT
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
    env = load_extension_env.load(root)
    missed = sorted(path for path in paths if lanes([path], env)["backend"] != "true")
    assert missed == [], f"known backend test inputs the lane skips: {missed}"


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


def _git(cwd: Path, *args: str) -> None:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    subprocess.run(["git", *identity, *args], cwd=cwd, check=True, capture_output=True)  # noqa: S603, S607


def _run(cwd: Path, **env: str) -> dict[str, str]:
    out = subprocess.run(  # noqa: S603 — fixed interpreter and the repository's own module
        [sys.executable, "-m", "scripts.ci_changes"],
        cwd=cwd,
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT), **env},
        capture_output=True,
        text=True,
        check=True,
    )
    return dict(line.split("=", 1) for line in out.stdout.splitlines())


def test_the_command_reads_the_pull_request_and_fails_open(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "app").mkdir()
    (tmp_path / "app/moved.py").write_text("x = 1\n" * 50)
    (tmp_path / "NOTES.md").write_text("one\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    (tmp_path / "NOTES.md").write_text("two\n")
    _git(tmp_path, "commit", "-qam", "docs")
    pull_request = {"EVENT": "pull_request", "BASE": "main"}

    answers = _run(tmp_path, **pull_request)
    assert answers == {**dict.fromkeys(FULL, "false"), "backend_tests": ""}
    # Outside a pull request, and when the base cannot be read: everything.
    assert _run(tmp_path, EVENT="workflow_dispatch", BASE="") == FULL
    assert _run(tmp_path, EVENT="pull_request", BASE="gone") == FULL

    # A file moved out of a folder a lane reads still counts as a change there.
    (tmp_path / "examples").mkdir()
    _git(tmp_path, "mv", "app/moved.py", "examples/moved.py")
    _git(tmp_path, "commit", "-qm", "move")
    assert _run(tmp_path, **pull_request)["backend"] == "true"
    _git(tmp_path, "reset", "-q", "--hard", "HEAD~1")

    # git quotes a name that is not ASCII; the quoted form would match no lane.
    (tmp_path / "ios").mkdir()
    (tmp_path / "ios/Größe.swift").write_text("")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "name")
    assert _run(tmp_path, **pull_request)["ios"] == "true"
