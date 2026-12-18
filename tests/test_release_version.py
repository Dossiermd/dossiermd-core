"""The release tag must match every version file, and the Android version code grows with it."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import release_version  # noqa: E402


def _tree(tmp_path: Path, version: str = "1.4.2", lock: str | None = None) -> Path:
    for project in release_version.PROJECTS:
        (tmp_path / project).mkdir(parents=True, exist_ok=True)
        (tmp_path / project / "pyproject.toml").write_text(
            f'[project]\nname = "x{project}"\nversion = "{version}"\n'
        )
    (tmp_path / "uv.lock").write_text(
        f'[[package]]\nname = "x"\nversion = "{lock or version}"\nsource = {{ editable = "." }}\n\n'
        '[[package]]\nname = "dep"\nversion = "9.9.9"\nsource = { registry = "https://pypi.org/simple" }\n'
    )
    for package in release_version.PACKAGES:
        (tmp_path / package).mkdir(parents=True, exist_ok=True)
        (tmp_path / package / "package.json").write_text(json.dumps({"version": version}))
    lock_version = lock or version
    (tmp_path / "web" / "package-lock.json").write_text(
        json.dumps({"version": lock_version, "packages": {"": {"version": lock_version}}})
    )
    # A package that does not ship with the release keeps its own version.
    ignored = tmp_path / "web" / "node_modules" / "dep"
    ignored.mkdir(parents=True)
    (ignored / "package.json").write_text(json.dumps({"version": "9.9.9"}))
    return tmp_path


def test_the_repository_version_files_agree() -> None:
    stated = set(release_version.version_files(release_version.ROOT).values())
    assert len(stated) == 1, stated
    assert release_version.check(f"v{stated.pop()}") == []


def test_a_tag_that_matches_every_file_passes(tmp_path: Path) -> None:
    assert release_version.check("v1.4.2", _tree(tmp_path)) == []


def test_every_file_that_disagrees_is_named(tmp_path: Path) -> None:
    problems = release_version.check("v1.4.3", _tree(tmp_path))
    # every pyproject.toml, the workspace project in uv.lock, every package.json, and web's
    # lock file (version and packages[''])
    assert len(problems) == len(release_version.PROJECTS) + 1 + len(release_version.PACKAGES) + 2
    assert all("the tag says 1.4.3" in problem for problem in problems)


def test_a_stale_lock_file_is_caught(tmp_path: Path) -> None:
    problems = release_version.check("v1.4.2", _tree(tmp_path, lock="1.4.1"))
    assert [p.split(" says")[0] for p in problems] == [
        "uv.lock (x)",
        "web/package-lock.json",
        "web/package-lock.json (packages[''])",
    ]


@pytest.mark.parametrize(
    "tag", ["1.4.2", "v1.4", "v1.4.2-rc1", "v01.4.2", "v1.4.2 ", "v1.4.100", "v1.100.0"]
)
def test_a_tag_that_is_not_a_plain_release_is_refused(tag: str) -> None:
    with pytest.raises(release_version.VersionError):
        release_version.check(tag)


@pytest.mark.parametrize(
    ("version", "build", "code"),
    [("0.2.0", 0, 20000), ("0.2.0", 3, 20003), ("0.2.1", 0, 20100), ("1.0.0", 0, 1000000)],
)
def test_android_code(version: str, build: int, code: int) -> None:
    assert release_version.android_code(version, build) == code


def test_the_android_code_grows_with_every_later_version() -> None:
    ordered = [
        ("0.2.0", 99),
        ("0.2.1", 0),
        ("0.3.0", 0),
        ("0.99.99", 99),
        ("1.0.0", 1),
        ("2099.99.99", 99),
    ]
    codes = [release_version.android_code(v, b) for v, b in ordered]
    assert codes == sorted(codes)
    assert codes[-1] < 2_100_000_000


@pytest.mark.parametrize(
    ("version", "build"), [("0.2.0", 100), ("0.2.0", -1), ("2100.0.0", 0), ("0.100.0", 0)]
)
def test_an_android_code_out_of_range_is_refused(version: str, build: int) -> None:
    with pytest.raises(release_version.VersionError):
        release_version.android_code(version, build)
