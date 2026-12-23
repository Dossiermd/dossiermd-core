"""Guard `scripts/check_kotlin_sources.py` check 5: windows the app lock could not cover.

Each test drives the real script, as CI and the pre-commit hook do, over a planted file.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]
_SCRIPT = _REPO / "scripts" / "check_kotlin_sources.py"

_REFUSED = (
    "import androidx.compose.material3.AlertDialog",
    "import androidx.compose.ui.window.Dialog",
    "import androidx.compose.ui.window.Popup",
    "import androidx.compose.material3.ModalBottomSheet as Sheet",
    "fun X() { androidx.compose.material3.DropdownMenu(true, {}) {} }",
    "import androidx.compose.material3.*\n\nfun X() { AlertDialog({}, {}) }",
    "import androidx.compose.material3.*\n\nfun X() { DropdownMenu(\n    true, {}) {} }",
    "import androidx.compose.material3.*\n\nfun X() { ExposedDropdownMenu(true, {}) {} }",
    "fun X(c: Context) { android.app.DatePickerDialog(c).show() }",
)

_ALLOWED = (
    "import com.dossiermd.ui.design.AlertDialog\n\nfun X() { AlertDialog({}, {}) }",
    "import androidx.compose.material3.*\nimport com.dossiermd.ui.design.AlertDialog\n\n"
    "fun X() { AlertDialog({}, {}) }",
    "import androidx.compose.material3.DropdownMenuItem",
    "import androidx.compose.material3.AlertDialogDefaults",
    "import androidx.compose.ui.window.DialogProperties",
    "import androidx.compose.material3.*\n\nfun X() { FormDialog({}) }",
    "// import androidx.compose.ui.window.Dialog",
)


def _run(
    root: Path, body: str, tree: str = "main", name: str = "Planted.kt"
) -> subprocess.CompletedProcess[str]:
    pkg_dir = root / "android/app/src" / tree / "java/com/dossiermd/ui/design"
    pkg_dir = pkg_dir if name == "AppWindows.kt" else pkg_dir.parent
    pkg_dir.mkdir(parents=True)
    path = pkg_dir / name
    package = "com.dossiermd.ui" + (".design" if name == "AppWindows.kt" else "")
    path.write_text(f"package {package}\n\n{body}\n")
    return subprocess.run(  # noqa: S603 - fixed argv, no shell, the path is a tmp_path fixture
        [sys.executable, str(_SCRIPT), str(path)], capture_output=True, text=True, cwd=_REPO
    )


@pytest.mark.parametrize("body", _REFUSED)
def test_an_uncovered_window_is_refused(tmp_path: Path, body: str) -> None:
    result = _run(tmp_path, body)
    assert result.returncode == 1, f"guard did not fire on {body!r}"
    assert "the app lock cannot cover" in result.stderr


@pytest.mark.parametrize("body", _ALLOWED)
def test_a_wrapped_window_passes(tmp_path: Path, body: str) -> None:
    result = _run(tmp_path, body)
    assert result.returncode == 0, result.stderr


def test_the_wrappers_and_tests_are_exempt(tmp_path: Path) -> None:
    assert _run(tmp_path / "a", _REFUSED[0], name="AppWindows.kt").returncode == 0
    assert _run(tmp_path / "b", _REFUSED[0], tree="test").returncode == 0
