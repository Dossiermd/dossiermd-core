"""The secret scan on pull requests: secret-scan.yml, .github/scripts/secret-scan.sh, .gitleaks.toml.

A credential that reaches the default branch stays in every later clone, so the scan has to
run before the merge and has to fail the check. These tests pin the workflow's shape and run
the script against a fake ``docker``: what it scans, that the scanner image is pinned by
digest, that the log never shows a match, that a scan which read nothing is a failure, that the
rule set stays gitleaks' own with one named exception, and that a finding can be switched off
only in ``.gitleaks.toml``, with a reason.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github/workflows/secret-scan.yml"
SCRIPT = ROOT / ".github/scripts/secret-scan.sh"
CONFIG = ROOT / ".gitleaks.toml"
BASE_RULES = "[extend]\nuseDefault = true\n"
SECRETS_USE = re.compile(r"\bsecrets\s*[.\[:]")  # ${{ secrets.X }}, secrets[...], secrets: inherit
CLEAN = "5:00PM INF 2 commits scanned.\n5:00PM INF no leaks found\n"
FINDING = (
    "Finding:     token = REDACTED\nRuleID:      github-pat\nFile:        conf.txt\n"
    "5:00PM INF 2 commits scanned.\n5:00PM WRN leaks found: 1\n"
)
# What the scanner printed, with exit status 0, when git could not read the history.
GIT_FAILED = (
    "5:00PM ERR [git] fatal: unable to create temporary object directory\n"
    '5:00PM ERR error="stderr is not empty"\n'
    "5:00PM INF 0 commits scanned.\n5:00PM INF no leaks found\n"
)


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def _job() -> dict:
    (job,) = _workflow()["jobs"].values()
    return job


def test_runs_on_every_ready_pull_request_and_by_hand() -> None:
    triggers = _workflow()[True]  # PyYAML reads `on:` as True
    assert set(triggers) == {"workflow_call", "workflow_dispatch"}
    # ci.yml calls it on every ready pull request. No path filter: any file can hold a secret.
    ci = yaml.safe_load((WORKFLOW.parent / "ci.yml").read_text())
    assert ci[True]["pull_request"] == {
        "types": ["opened", "synchronize", "reopened", "ready_for_review"]
    }
    caller = ci["jobs"]["secret-scan"]
    assert caller["uses"] == "./.github/workflows/secret-scan.yml"
    assert caller["if"] == "github.event_name != 'pull_request' || !github.event.pull_request.draft"
    job = _job()
    assert job["name"] == "Secret scan (pull request commits)"
    assert "if" not in job


def test_the_job_holds_no_secret_and_only_a_read_token() -> None:
    assert _workflow()["permissions"] == {"contents": "read"}
    assert "permissions" not in _job()
    assert not SECRETS_USE.search(yaml.safe_dump(_workflow()))
    # The scanner is a container, so it runs where Docker is: on GitHub's runner.
    assert _job()["runs-on"] == "ubuntu-latest"
    checkout, scan = _job()["steps"]
    assert re.fullmatch(r"actions/checkout@[0-9a-f]{40}", checkout["uses"])
    assert checkout["with"] == {"fetch-depth": 0, "persist-credentials": False}
    # Refs reach the shell through the environment, never by interpolation into the script.
    assert scan["run"] == "bash .github/scripts/secret-scan.sh"
    assert scan["env"] == {
        "BASE": "${{ github.base_ref || inputs.base || github.event.repository.default_branch }}"
    }
    # No report file or upload: a report would hold the finding in the clear.
    assert "--report-path" not in SCRIPT.read_text()


def test_the_rules_are_the_scanner_defaults_minus_one_named_rule() -> None:
    config = tomllib.loads(CONFIG.read_text())
    assert set(config) <= {"extend", "allowlists"}
    assert config["extend"] == {"useDefault": True, "disabledRules": ["generic-api-key"]}


def test_an_allowlist_entry_gives_a_reason_names_its_rule_and_matches_by_content() -> None:
    for entry in tomllib.loads(CONFIG.read_text()).get("allowlists", []):
        assert entry["description"].strip(), entry
        assert entry["targetRules"], entry
        assert entry.get("stopwords") or entry.get("regexes"), entry
        # Never by place: a `paths` or `commits` entry exempts a whole file or commit, real
        # secrets included.
        assert set(entry) <= {"description", "targetRules", "stopwords", "regexes"}, entry


def test_findings_are_switched_off_in_one_place_only() -> None:
    # The scanner reads this file from the repository root without being asked, and the
    # script refuses to run with one (see below).
    assert not (ROOT / ".gitleaksignore").exists()


def _env(**extra: str) -> dict[str, str]:
    # Without git's own variables: under a git hook they point every git command at the
    # real repository, and this test must only ever touch its temporary one.
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | extra


def _git(repo: Path, *args: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(  # noqa: S603 — fixed git commands on a temporary repository
        ["git", *identity, *args],  # noqa: S607 — git from PATH
        cwd=repo,
        env=_env(),
        check=True,
        capture_output=True,
    )


@pytest.fixture
def scan(tmp_path: Path):
    """Run the script in a temporary repository, with a fake ``docker`` first on PATH."""
    if not (shutil.which("git") and shutil.which("bash")):
        if os.environ.get("GITHUB_ACTIONS"):
            pytest.fail("the secret-scan script test requires git and bash")
        pytest.skip("the secret-scan script test requires git and bash")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "work")
    (repo / "a.txt").write_text("a\n")
    (repo / ".gitleaks.toml").write_text(BASE_RULES)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/master", "HEAD")
    (repo / "b.txt").write_text("b\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "docker"
    fake.write_text(
        '#!/usr/bin/env bash\nprintf \'%s\\n\' "$@" > "$FAKE_ARGS"\n'
        'printf \'%s\' "$FAKE_OUTPUT"\nexit "$FAKE_STATUS"\n'
    )
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    args_file = tmp_path / "docker-args"

    def run(output: str, status: int, base: str = "master"):
        args_file.unlink(missing_ok=True)
        env = _env(
            PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            BASE=base,
            FAKE_ARGS=str(args_file),
            FAKE_OUTPUT=output,
            FAKE_STATUS=str(status),
        )
        result = subprocess.run(  # noqa: S603 — the repository's own script
            ["bash", str(SCRIPT)],  # noqa: S607 — bash from PATH
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
        )
        args = args_file.read_text().splitlines() if args_file.exists() else None
        return result, args

    return run, repo


def test_a_clean_scan_passes_and_the_scanner_is_called_as_pinned(scan) -> None:
    run, repo = scan
    result, args = run(CLEAN, 0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "scanning 1 commit(s) that this change adds to origin/master." in result.stdout
    assert args is not None
    image = args[args.index("git") - 1]
    assert re.fullmatch(r"ghcr\.io/gitleaks/gitleaks:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}", image), (
        image
    )
    mounts = args[: args.index(image)]
    assert mounts[:6] == ["run", "--rm", "--network", "none", "-v", f"{repo}:/repo"]
    assert mounts[6] == "-v"
    assert re.fullmatch(r".+:/config:ro", mounts[7]), mounts
    assert len(mounts) == 8
    assert args[args.index("git") :] == [
        "git",
        "/repo",
        # The rules of the BASE branch, mounted read-only: never the change's own copy.
        "--config",
        "/config/gitleaks.toml",
        # Commit by commit from the base, with what merge commits changed, and every file
        # read as text: a `-diff` attribute must not hide a file from the scan.
        "--log-opts=--text --remerge-diff origin/master..HEAD",
        # A `gitleaks:allow` comment in the scanned change does not switch a finding off.
        "--ignore-gitleaks-allow",
        # --verbose prints the match unless --redact is set: the two go together.
        "--verbose",
        "--redact",
        "--no-banner",
        "--no-color",
        "--exit-code",
        "1",
    ]


def test_a_finding_fails_the_check(scan) -> None:
    run, _ = scan
    result, _ = run(FINDING, 1)
    assert result.returncode == 1
    assert "::error::the scan found what looks like a secret" in result.stdout


def test_a_scan_that_read_nothing_fails_although_the_scanner_exits_0(scan) -> None:
    # Regression: on a read-only mount git cannot compute --remerge-diff. The scanner logged
    # the git error, scanned 0 commits and exited 0, so a real secret would have passed.
    run, _ = scan
    result, _ = run(GIT_FAILED, 0)
    assert result.returncode == 1
    assert "::error::the scanner could not read the commits" in result.stdout


@pytest.mark.parametrize("output", ["", "docker: Error response from daemon: pull denied\n"])
def test_a_scan_that_never_ran_fails(scan, output: str) -> None:
    run, _ = scan
    for status in (0, 125):
        result, _ = run(output, status)
        assert result.returncode == 1
        assert "::error::the scanner could not read the commits" in result.stdout


def test_the_repository_is_not_mounted_read_only() -> None:
    # See the regression above: git writes temporary objects for --remerge-diff.
    script = SCRIPT.read_text()
    assert '-v "${repo}:/repo" ' in script
    assert '"${repo}:/repo:ro"' not in script


def test_the_scanner_reads_the_base_branchs_rules_not_the_changes(scan, tmp_path: Path) -> None:
    # Regression: the scan read .gitleaks.toml from the change itself, so a pull request
    # could add an allowlist entry (or switch a rule off) beside the secret it hides.
    run, repo = scan
    (repo / ".gitleaks.toml").write_text(BASE_RULES + '\n[[allowlists]]\npaths = [".*"]\n')
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "weaken the rules")
    captured = tmp_path / "rules-seen"
    fake = tmp_path / "bin" / "docker"
    fake.write_text(
        '#!/usr/bin/env bash\nprintf \'%s\\n\' "$@" > "$FAKE_ARGS"\n'
        'for a in "$@"; do case "$a" in *:/config:ro) cp "${a%:/config:ro}/gitleaks.toml" '
        f'"{captured}";; esac; done\n'
        'printf \'%s\' "$FAKE_OUTPUT"\nexit "$FAKE_STATUS"\n'
    )
    result, _ = run(CLEAN, 0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert captured.read_text() == BASE_RULES


def test_a_base_without_rules_fails_before_the_scanner_runs(scan) -> None:
    run, repo = scan
    _git(repo, "rm", "-q", ".gitleaks.toml")
    _git(repo, "commit", "-q", "-m", "drop rules")
    _git(repo, "update-ref", "refs/remotes/origin/master", "HEAD")
    (repo / "c.txt").write_text("c\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change")
    result, args = run(CLEAN, 0)
    assert result.returncode == 1
    assert "::error::could not read .gitleaks.toml from origin/master" in result.stdout
    assert args is None


def test_commits_that_git_cannot_read_fail_before_the_scanner_runs(scan) -> None:
    # The scanner does not pass git's exit status on, so the script reads the commits itself
    # first. Here the change's file is missing from the object store: `git log -p` fails.
    run, repo = scan
    blob = subprocess.run(  # noqa: S603 — a fixed git command on a temporary repository
        ["git", "rev-parse", "HEAD:b.txt"],  # noqa: S607 — git from PATH
        cwd=repo,
        env=_env(),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    (repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
    result, args = run(CLEAN, 0)
    assert result.returncode == 1
    assert "::error::git could not read the commits" in result.stdout
    assert args is None


def test_an_ignore_file_in_the_repository_fails_before_the_scanner_runs(scan) -> None:
    run, repo = scan
    (repo / ".gitleaksignore").write_text("0000000:conf.txt:github-pat:1\n")
    result, args = run(CLEAN, 0)
    assert result.returncode == 1
    assert "::error::.gitleaksignore is not used in this repository" in result.stdout
    assert args is None


def test_a_missing_base_fails_before_the_scanner_runs(scan) -> None:
    run, _ = scan
    result, args = run(CLEAN, 0, base="no-such-branch")
    assert result.returncode == 1
    assert "::error::could not find origin/no-such-branch" in result.stdout
    assert args is None
