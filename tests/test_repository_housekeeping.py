"""Design previews stay local without excluding nested application assets."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_preview_ignore_rules_are_scoped_to_the_repository_root():
    rules = set((ROOT / ".gitignore").read_text().splitlines())
    assert {"/*.html", "/*.png"} <= rules
    assert not {"*.html", "*.png"} & rules


def test_no_empty_sha_artifacts_remain():
    assert not [path for path in ROOT.glob("sha-*") if path.is_file() and not path.stat().st_size]


def test_readme_signs_up_in_the_browser_and_calls_the_public_api():
    # Under the shipped DM_TNO_MODE=enforce a curl sign-up is refused (opaque_required), so the
    # README signs up in the browser and shows a public API call instead.
    readme = (ROOT / "README.md").read_text()
    assert '/auth/register"' not in readme and "localhost:7400/auth/register" not in readme
    assert "localhost:7400/api/v1/whoami" in readme
    assert '"/whoami"' in (ROOT / "app/api/v1/core.py").read_text()


SIGNING_RULES = {
    "*.jks",
    "*.keystore",
    "keystore.properties",
    "*.p12",
    "*.pfx",
    "*.p8",
    "*.mobileprovision",
}


def test_signing_material_is_ignored():
    rules = set((ROOT / ".gitignore").read_text().splitlines())
    assert SIGNING_RULES | {".env", "*.key", "*.pem"} <= rules
    assert "/node_modules/" in rules


def test_no_signing_material_or_key_file_is_tracked():
    try:
        result = subprocess.run(  # noqa: S603 — read-only tracked-file inventory
            ["git", "ls-files", "-z"],  # noqa: S607 — git from PATH
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        result = None
    if result is None or result.returncode != 0:
        if os.environ.get("GITHUB_ACTIONS"):
            pytest.fail("the tracked-file inventory requires git and a work tree")
        pytest.skip("the tracked-file inventory requires git and a work tree")
    suffixes = tuple(rule.removeprefix("*") for rule in SIGNING_RULES | {"*.key", "*.pem"})
    tracked = [path for path in result.stdout.split("\0") if path]
    assert not [path for path in tracked if path.endswith(suffixes) or path.endswith("/.env")]
    assert ".env" not in tracked
    # Installed npm packages (native binaries included) are never committed.
    assert not [path for path in tracked if "node_modules/" in path]
