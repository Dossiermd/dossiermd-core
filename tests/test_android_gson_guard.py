"""Guard `scripts/check_kotlin_sources.py` check 6: shipped Kotlin uses the app's one Gson."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_kotlin_sources.py"


def _run(tmp_path: Path, tree: str, code: str) -> subprocess.CompletedProcess[str]:
    path = tmp_path / f"android/app/src/{tree}/java/com/dossiermd/X.kt"
    path.parent.mkdir(parents=True)
    path.write_text(f"package com.dossiermd\n\n{code}\n")
    return subprocess.run(  # noqa: S603 - fixed argv, no shell, the path is a tmp_path fixture
        [sys.executable, str(_SCRIPT), str(path)], capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize(
    "code",
    [
        "private val gson = Gson()",
        "val x = com.google.gson.Gson().fromJson(json, X::class.java)",
    ],
)
def test_a_bare_gson_is_refused_in_shipped_code_only(tmp_path: Path, code: str) -> None:
    refused = _run(tmp_path / "main", "main", code)
    assert refused.returncode == 1
    assert "AppGson" in refused.stderr
    assert _run(tmp_path / "test", "test", code).returncode == 0


@pytest.mark.parametrize("tree", ["main", "test"])
def test_a_converter_with_its_own_gson_is_refused_in_tests_too(tmp_path: Path, tree: str) -> None:
    refused = _run(tmp_path, tree, "val c = GsonConverterFactory.create()")
    assert refused.returncode == 1
    assert "AppGson" in refused.stderr


def test_the_shared_gson_and_a_comment_pass(tmp_path: Path) -> None:
    code = "// not Gson()\nval c = GsonConverterFactory.create(AppGson)"
    assert _run(tmp_path, "main", code).returncode == 0
