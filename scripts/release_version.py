#!/usr/bin/env python3
"""The release version: the version files must agree with the tag, and the Android version code.

    python3 scripts/release_version.py check v0.2.0       # every version file says 0.2.0
    python3 scripts/release_version.py android-code 0.2.0 3   # -> 20003

A release is a ``vX.Y.Z`` tag (ADR-0069). The version is written by hand in every ``pyproject.toml``
of the uv workspace (recorded again in ``uv.lock``) and in every ``package.json`` (and its
``package-lock.json``), so ``check`` refuses a tag that any of them disagrees with. The
release workflow runs it before it builds anything.

``android-code`` turns a version and a build number into the Android ``versionCode``. A store
accepts an upload only with a higher code than the last, so the code grows with the version:
``major * 1_000_000 + minor * 10_000 + patch * 100 + build``, so the minor and patch versions
stay below 100. The build number counts the uploads of one version, from 0 to 99.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = re.compile(r"(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]?)\.(0|[1-9][0-9]?)")
TAG = re.compile(f"v{VERSION.pattern}")
# Android's versionCode must stay below 2_100_000_000.
MAX_MAJOR = 2099
MAX_BUILD = 99


class VersionError(ValueError):
    pass


def parse(text: str, pattern: re.Pattern[str] = VERSION) -> tuple[int, int, int]:
    match = pattern.fullmatch(text)
    if not match:
        raise VersionError(f"{text!r} is not a release version")
    major, minor, patch = (int(part) for part in match.groups())
    if major > MAX_MAJOR:
        raise VersionError(f"{text!r}: major version above {MAX_MAJOR}")
    return major, minor, patch


# What ships as part of a release must state the release version: the uv workspace's projects
# (pyproject.toml, and their entries in uv.lock) and the npm packages (package.json and its lock
# file). A new project or package that ships joins its list.
PROJECTS = ("", "ai", "kms")
PACKAGES = ("", "admin", "devdocs", "shared", "viewer", "web", "web/e2e")


def version_files(root: Path) -> dict[str, str | None]:
    """Every file that states the version → the version it states (None when it states none)."""
    found: dict[str, str | None] = {}
    for project in PROJECTS:
        pyproject = root / project / "pyproject.toml"
        found[str(pyproject.relative_to(root))] = tomllib.loads(pyproject.read_text())[
            "project"
        ].get("version")
    uv_lock = root / "uv.lock"
    if uv_lock.exists():
        for entry in tomllib.loads(uv_lock.read_text()).get("package", []):
            source = entry.get("source", {})
            if "editable" in source or "virtual" in source:  # a workspace project
                found[f"uv.lock ({entry['name']})"] = entry.get("version")
    for package in PACKAGES:
        manifest = root / package / "package.json"
        found[str(manifest.relative_to(root))] = json.loads(manifest.read_text()).get("version")
        lock = manifest.with_name("package-lock.json")
        if lock.exists():
            data = json.loads(lock.read_text())
            name = str(lock.relative_to(root))
            found[name] = data.get("version")
            found[f"{name} (packages[''])"] = data.get("packages", {}).get("", {}).get("version")
    return found


def check(tag: str, root: Path = ROOT) -> list[str]:
    """The files whose version is not the tag's. An empty list means the tag may be released."""
    major, minor, patch = parse(tag, TAG)
    want = f"{major}.{minor}.{patch}"
    return [
        f"{name} says {stated!r}, the tag says {want}"
        for name, stated in version_files(root).items()
        if stated != want
    ]


def android_code(version: str, build: int = 0) -> int:
    major, minor, patch = parse(version)
    if not 0 <= build <= MAX_BUILD:
        raise VersionError(f"build number {build} is outside 0 to {MAX_BUILD}")
    return major * 1_000_000 + minor * 10_000 + patch * 100 + build


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    check_cmd = commands.add_parser("check", help="every version file must state the tag")
    check_cmd.add_argument("tag")
    code_cmd = commands.add_parser("android-code", help="print the Android versionCode")
    code_cmd.add_argument("version")
    code_cmd.add_argument("build", nargs="?", type=int, default=0)
    args = parser.parse_args(argv)
    try:
        if args.command == "android-code":
            print(android_code(args.version, args.build))
            return 0
        problems = check(args.tag)
    except VersionError as exc:
        print(f"::error::{exc}")
        return 1
    for problem in problems:
        print(f"::error::{problem}")
    if problems:
        print("Bump the version in every file above in one pull request, then tag again.")
        return 1
    print(f"Every version file states {args.tag[1:]}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
