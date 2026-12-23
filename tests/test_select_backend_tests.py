"""scripts/select_backend_tests.py: a client-only pull request runs only the tests that read clients."""

from __future__ import annotations

import ast
import warnings
from pathlib import Path

import pytest

from scripts.select_backend_tests import CLIENT_ROOTS, ROOT, select


@pytest.mark.parametrize(
    "changed",
    [
        [],
        [""],
        ["app/main.py"],
        ["web/src/lib/sleep.ts", "app/services/sleep.py"],
        ["web/src/lib/sleep.ts", "tests/fixtures/account_format_v1.json"],
        ["android/app/src/main/java/A.kt", "openapi.json"],
        ["webapp/x.ts"],
        # The workflows that run this suite, and the Python its lanes import.
        [".github/workflows/backend.yml"],
        [".github/workflows/backend-pg-security.yml"],
        [".github/workflows/ci.yml", "web/src/lib/sleep.ts"],
        [".github/scripts/saved_image_id.py"],
        [".github/workflows/sast.yml", "app/main.py"],
    ],
)
def test_anything_beyond_client_paths_runs_everything(changed):
    assert select(changed) is None


def _tree(root: Path, files: dict[str, str]) -> Path:
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
    return root


def test_selection_follows_helpers_scripts_and_one_test_hop(tmp_path):
    root = _tree(
        tmp_path,
        {
            "tests/helper.py": 'SOURCE = ROOT / "android" / "app"\n',
            "tests/wrapper.py": "from tests.helper import SOURCE\n",
            "scripts/scan.py": 'FILES = root.rglob("*.kt")\n',
            "tests/test_direct.py": 'TEXT = (ROOT / "web/src/lib/x.ts").read_text()\n',
            "tests/test_helper_user.py": "from tests import wrapper\n",
            "tests/test_script_runner.py": 'run(["python", "scripts/scan.py"])\n',
            "tests/test_hop.py": "from tests.test_direct import TEXT\n",
            "tests/test_two_hops.py": "from tests.test_hop import TEXT\n",
            "tests/test_backend.py": 'REALM = "admin"\nCLIENTS = ("web", "android")\n',
            "tests/test_mentions_word.py": "# the helper module is not imported here\n",
        },
    )
    assert select(["ios/DossierMD/App.swift"], root) == [
        "tests/test_direct.py",
        "tests/test_helper_user.py",
        "tests/test_hop.py",
        "tests/test_script_runner.py",
    ]


def test_a_markdown_change_selects_only_its_readers(tmp_path):
    root = _tree(
        tmp_path,
        {
            "tests/test_guide.py": 'GUIDE = ROOT / "guides" / "ISSUE_GUIDE.md"\n',
            "tests/test_other.py": "x = 1\n",
            "tests/test_client.py": 'ROOT / "web/src/x.ts"\n',
        },
    )
    assert select(["guides/ISSUE_GUIDE.md"], root) == ["tests/test_guide.py"]
    assert select(["guides/ISSUE_GUIDE.md", "web/src/x.ts"], root) == [
        "tests/test_client.py",
        "tests/test_guide.py",
    ]
    assert select(["guides/ISSUE_GUIDE.md", "app/main.py"], root) is None


def test_a_ci_change_selects_the_tests_that_read_ci_files(tmp_path):
    root = _tree(
        tmp_path,
        {
            "tests/test_globs.py": 'WORKFLOWS = ROOT / ".github" / "workflows"\n',
            "tests/test_cla.py": 'SCRIPT = "cla.cjs"\n',
            "tests/test_other.py": "x = 1\n",
            "tests/test_client.py": 'ROOT / "web/src/x.ts"\n',
        },
    )
    assert select([".github/scripts/cla.cjs"], root) == ["tests/test_cla.py", "tests/test_globs.py"]
    assert select([".github/workflows/sast.yml", "web/src/x.ts"], root) == [
        "tests/test_client.py",
        "tests/test_globs.py",
    ]


def test_every_test_naming_a_client_path_is_selected():
    # The pin: a test that reads a client file runs when a client file changes.
    readers = set()
    for path in sorted((ROOT / "tests").glob("**/test_*.py")):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)  # another file's escape sequences
            tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value.startswith(tuple(f"{root}/" for root in CLIENT_ROOTS))
            ):
                readers.add(path.relative_to(ROOT).as_posix())
                break
    assert readers, "the scan found no client readers; the guard would be vacuous"
    selected = set(select(["web/src/lib/sleep.ts"]) or [])
    assert readers <= selected, sorted(readers - selected)


@pytest.mark.parametrize(
    "known",
    [
        "tests/test_patient_formatting_gate.py",  # via scripts/check_patient_formatting.py
        "tests/test_decimal_input_gate.py",  # via scripts/check_decimal_inputs.py
        "tests/test_viewer_assets.py",
        "tests/test_select_backend_tests.py",
    ],
)
def test_known_client_readers_are_selected(known):
    assert known in (select(["android/app/src/main/java/A.kt"]) or [])


def test_a_new_guide_selects_the_index_check():
    assert "tests/test_guidance_index.py" in select(["app/guide/not-listed-anywhere.md"])
