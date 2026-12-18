"""Ruff version drift guard: the pre-commit hook vs. the dev lock and pyproject pin.

`scripts/hooks/ruff.sh` (a pre-commit step in lefthook.yml) runs a dockerised ruff at an exact
`RUFF_VERSION`, while CI installs the exact release in `uv.lock`. The hook reads its version
from that lock to prevent drift: different minors let the hook pass files CI rejects.

That is not hypothetical: ruff 0.16 began formatting python blocks inside markdown
fences, which 0.15 ignores entirely. The pin read `ruff>=0.15,<0.17` while its own
comment said "Pinned to the 0.15 line" and the hook's comment said "pinned to match
pyproject's `ruff>=0.15,<0.16`" — both comments asserting a constraint the code did
not carry. The moment 0.16 shipped, CI resolved it and `ruff format --check .` went
red on four docs nobody had edited. Worse, that step sits BEFORE the test steps in
the backend job, so its failure marked mypy AND the entire backend suite
"skipped" on every branch until someone noticed (2026-08-25).

These tests execute the hook's version assignment and check the dev lock against
the pyproject range, so the hook and CI keep using the same formatter.
"""

import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]


def _hook_ruff_version() -> tuple[int, int, int]:
    """The exact version `scripts/hooks/ruff.sh` builds its docker image from."""
    text = (_REPO / "scripts" / "hooks" / "ruff.sh").read_text()
    match = re.search(r"^RUFF_VERSION=.*$", text, re.MULTILINE)
    assert match is not None, "could not find RUFF_VERSION in scripts/hooks/ruff.sh"
    assert "uv.lock" in match[0], "read the version from the audited lock"
    result = subprocess.run(  # noqa: S603 — trusted hook assignment, no Docker or git writes
        ["bash", "-c", match[0] + '\nprintf "%s" "$RUFF_VERSION"'],  # noqa: S607
        env={"REPO_ROOT": str(_REPO)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert re.fullmatch(r"\d+\.\d+\.\d+", result.stdout), result.stdout
    return tuple(int(part) for part in result.stdout.split("."))


def _pyproject_ruff_bounds() -> tuple[tuple[int, int], tuple[int, int]]:
    """The (lower, upper) minor bounds of pyproject's `ruff>=X.Y,<A.B` dev pin."""
    data = tomllib.loads((_REPO / "pyproject.toml").read_text())
    specs = [s for s in data["project"]["optional-dependencies"]["dev"] if re.match(r"^ruff\b", s)]
    assert len(specs) == 1, f"expected exactly one ruff dev pin, got {specs}"
    m = re.fullmatch(r"ruff>=(\d+)\.(\d+),<(\d+)\.(\d+)", specs[0].replace(" ", ""))
    # Parse-rot guard: the assertion below is only meaningful for this pin shape.
    assert m is not None, f"unexpected ruff pin shape: {specs[0]!r}"
    lo = (int(m.group(1)), int(m.group(2)))
    hi = (int(m.group(3)), int(m.group(4)))
    return lo, hi


def test_hook_ruff_version_satisfies_pyproject_pin() -> None:
    major, minor, patch = _hook_ruff_version()
    lo, hi = _pyproject_ruff_bounds()
    assert lo <= (major, minor) < hi, (
        f"scripts/hooks/ruff.sh pins ruff {major}.{minor}.{patch}, which is outside "
        f"pyproject's >={lo[0]}.{lo[1]},<{hi[0]}.{hi[1]}. The hook and CI would run "
        f"different ruff minors, so the hook passes files CI then fails. Move both."
    )


def test_pyproject_ruff_pin_spans_one_minor() -> None:
    """A range wider than one minor lets CI drift onto a formatter the hook never runs."""
    lo, hi = _pyproject_ruff_bounds()
    assert hi == (lo[0], lo[1] + 1), (
        f"ruff pin spans >={lo[0]}.{lo[1]},<{hi[0]}.{hi[1]} — more than one minor. "
        f"CI resolves the newest match, so a formatting change in a later minor lands "
        f"in CI without the hook ever seeing it."
    )


def test_hook_ruff_version_matches_dev_lock() -> None:
    lock = tomllib.loads((_REPO / "uv.lock").read_text())
    [version] = [package["version"] for package in lock["package"] if package["name"] == "ruff"]
    locked = tuple(int(part) for part in version.split("."))
    assert _hook_ruff_version() == locked, "The hook and CI must run the same ruff release."


def test_hook_reads_a_changed_lock_version(tmp_path, monkeypatch) -> None:
    (tmp_path / "scripts" / "hooks").mkdir(parents=True)
    shutil.copyfile(_REPO / "scripts/hooks/ruff.sh", tmp_path / "scripts/hooks/ruff.sh")
    (tmp_path / "uv.lock").write_text(
        '[[package]]\nname = "ruff-lsp"\nversion = "1.0.0"\n\n'
        '[[package]]\nname = "ruff"\nversion = "0.16.99"\nsource = { registry = "x" }\n'
    )
    monkeypatch.setattr(sys.modules[__name__], "_REPO", tmp_path)
    assert _hook_ruff_version() == (0, 16, 99)
