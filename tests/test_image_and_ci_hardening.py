"""Container image and CI hardening that a self-hosted install and the public CI rely on.

* every first-party Python image takes Debian's security fixes, and its code stays root's
* secret files never enter a build context
* the release refuses a tag whose commit is not on the default branch
* workflows keep no git credential, install npm packages without their scripts, and pin xcodegen
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from tests.edition import extension_tests

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
# Workflows that push or fetch with the checkout's credential: none in the core; an extension
# tree lists its own beside its tests.
try:
    PUSHING = set(extension_tests("ci_inputs").PUSHING)
except ImportError:
    PUSHING = set()


@pytest.mark.parametrize(
    "dockerfile",
    ["ai/Dockerfile", "kms/Dockerfile", "recovery_hsm/Dockerfile", "restore_runner/Dockerfile"],
)
def test_python_images_take_debian_security_fixes(dockerfile: str) -> None:
    text = (ROOT / dockerfile).read_text()
    assert re.search(r"apt-get update \\\n\s+&& apt-get upgrade -y --no-install-recommends", text)


@pytest.mark.parametrize("dockerfile", ["kms/Dockerfile", "recovery_hsm/Dockerfile"])
def test_the_runtime_user_cannot_write_its_own_code(dockerfile: str) -> None:
    chowns = re.findall(r"chown[^\n]*", (ROOT / dockerfile).read_text())
    assert not any(re.search(r"(^|\s)/app(\s|$)", line) for line in chowns), chowns


def test_secret_files_never_enter_a_build_context() -> None:
    rules = {line.strip() for line in (ROOT / ".dockerignore").read_text().splitlines()}
    assert {"**/.env", "**/*.env", "**/.env.*", "**/*.pem", "**/*.key"} <= rules


def test_release_signing_needs_the_tag_on_the_default_branch() -> None:
    jobs = yaml.safe_load((WORKFLOWS / "publish-release.yml").read_text())["jobs"]
    steps = jobs["verify"]["steps"]
    assert steps[0]["with"]["fetch-depth"] == 0
    guard = next(i for i, s in enumerate(steps) if "merge-base --is-ancestor" in s.get("run", ""))
    assert steps[guard]["env"]["DEFAULT_BRANCH"] == "${{ github.event.repository.default_branch }}"
    # Nothing is built or signed before the guard has passed.
    assert jobs["build"]["needs"] == "verify"
    assert "verify" in jobs["publish"]["needs"]


def _steps():
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for job in (yaml.safe_load(path.read_text()).get("jobs") or {}).values():
            for step in job.get("steps") or []:
                yield path.name, step


def test_checkouts_keep_no_credential() -> None:
    for name, step in _steps():
        if name in PUSHING or not str(step.get("uses", "")).startswith("actions/checkout@"):
            continue
        assert (step.get("with") or {}).get("persist-credentials") is False, name


_NPM_INSTALL = r"npm (?:--prefix \S+ )?(?:ci|install)\b[^\n&|;]*"


def test_npm_installs_run_no_package_scripts() -> None:
    for name, step in _steps():
        for command in re.findall(_NPM_INSTALL, step.get("run", "")):
            assert "--ignore-scripts" in command, (name, command)
    for script in (WORKFLOWS.parent / "scripts").glob("*.sh"):
        for command in re.findall(_NPM_INSTALL, script.read_text()):
            assert "--ignore-scripts" in command, (script.name, command)


def test_xcodegen_is_pinned() -> None:
    jobs = [
        job
        for name in ("ios.yml", "ios-tests.yml", "ios-build.yml")
        for job in yaml.safe_load((WORKFLOWS / name).read_text())["jobs"].values()
    ]
    pinned = [
        next(s for s in job["steps"] if 'xcodegen" generate' in s.get("run", "")) for job in jobs
    ]
    # One pinned release and checksum for every iOS workflow.
    assert len(pinned) == 3 and pinned[0] == pinned[1]
    assert {(s["env"]["XCODEGEN_VERSION"], s["env"]["XCODEGEN_SHA256"]) for s in pinned} == {
        (pinned[0]["env"]["XCODEGEN_VERSION"], pinned[0]["env"]["XCODEGEN_SHA256"])
    }
    step = pinned[0]
    assert re.fullmatch(r"\d+\.\d+\.\d+", step["env"]["XCODEGEN_VERSION"])
    assert re.fullmatch(r"[0-9a-f]{64}", step["env"]["XCODEGEN_SHA256"])
    run = step["run"]
    # Nothing from the download runs before its checksum is checked, and Homebrew is not used.
    assert "brew " not in run
    assert run.index("shasum -a 256 --check") < run.index("unzip") < run.index("bin/xcodegen")


def test_ios_tests_are_ad_hoc_signed() -> None:
    """An unsigned simulator app has no keychain access, so every TokenStore write in a test fails."""
    jobs = [
        job
        for name in ("ios-tests.yml", "ios-build.yml")
        for job in yaml.safe_load((WORKFLOWS / name).read_text())["jobs"].values()
    ]
    tests = [
        s["run"]
        for job in jobs
        for s in job.get("steps", [])
        if "xcodebuild test" in s.get("run", "")
    ]
    assert tests
    for run in tests:
        assert "CODE_SIGNING_ALLOWED=NO" not in run
        assert "CODE_SIGN_IDENTITY=-" in run
