"""scripts/ci_changes.py: the browser lanes skip only a change the running app cannot see."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ci_changes import app_changed

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "changed",
    [
        ["devdocs/docs/reference/ci-gates.md"],
        ["devdocs/src/components/playground/Lab.tsx", "README.md"],
        ["android/app/src/main/java/com/dossiermd/ui/SleepScreen.kt"],
        ["ios/DossierMD/Screens/SleepScreen.swift", "app/CLAUDE.md"],
        [".github/workflows/sast.yml", ".github/scripts/cla.cjs", ".github/scripts/cla.test.cjs"],
        [".github/ISSUE_TEMPLATE/feature.md"],
    ],
)
def test_a_change_the_app_never_runs_skips_the_browser_lanes(changed):
    assert app_changed(changed) is False


@pytest.mark.parametrize(
    "changed",
    [
        [],
        [""],
        ["app/main.py"],
        ["web/src/lib/sleep.ts"],
        ["shared/src/brand/BrandMark.tsx"],
        ["migrations/versions/0001_baseline.py"],
        ["docker-compose.yml"],
        ["requirements.txt"],
        ["LICENSE"],
        ["NOTICE"],
        # The lanes' own definitions and runners.
        [".github/workflows/ci.yml"],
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
def test_anything_else_runs_them(changed):
    assert app_changed(changed) is True


def test_the_script_reads_stdin_and_prints_one_output_line():
    out = subprocess.run(  # noqa: S603 — fixed interpreter and the repository's own script
        [sys.executable, "-I", "scripts/ci_changes.py"],
        input="devdocs/docs/index.md\nREADME.md\n",
        capture_output=True,
        text=True,
        check=True,
        cwd=ROOT,
    )
    assert out.stdout == "app=false\n"
