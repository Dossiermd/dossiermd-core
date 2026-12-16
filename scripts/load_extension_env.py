#!/usr/bin/env python3
"""Tell a CI job whether this checkout holds an extension tree, and which.

A checkout may hold one top-level directory with an ``extension.env`` file: an extension's
own source tree, which the public repository does not have. This reads that file and writes
its settings to ``$GITHUB_ENV``, so the same workflow runs the core alone where there is no
such tree and the full edition where there is one. Every key in ``KEYS`` is written, empty
when the file does not set it, so a job never falls back to a default it did not choose.

The file is parsed, never sourced. A line is blank, a ``#`` comment or ``KEY=value``; the key
must be in ``KEYS`` and the value must match its pattern. Anything else fails the job.

    python3 scripts/load_extension_env.py            # append to $GITHUB_ENV
    python3 scripts/load_extension_env.py --print    # print the KEY=value lines
    python3 scripts/load_extension_env.py --get KEY  # print one value, for one step only
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILENAME = "extension.env"

_NAME = r"[a-z][a-z0-9_]*"
KEYS: dict[str, re.Pattern[str]] = {
    # The packages the api, the worker and the tests load (app/extensions.py).
    "DM_EXTENSIONS": re.compile(rf"{_NAME}(,{_NAME})*"),
    # The extension's tree, relative to the repository root: the directory holding the file.
    "DM_EXTENSION_DIR": re.compile(_NAME),
    # The package of the extension's own test cases (tests/edition.py).
    "DM_EXTENSION_TESTS": re.compile(rf"{_NAME}(\.{_NAME})*"),
    # The web and console extension, relative to the repository root.
    "DM_CLIENT_EXTENSION": re.compile(_NAME),
    # More client folders (beside web, admin, viewer, shared, android, ios) whose change alone
    # runs only the backend tests that read client files (scripts/select_backend_tests.py).
    "DM_EXTENSION_CLIENT_ROOTS": re.compile(rf"{_NAME}(,{_NAME})*"),
    # More paths whose change runs the gates: an extended regular expression of path prefixes,
    # only ever used as a pattern, never expanded by a shell.
    "DM_EXTENSION_CI_PATHS": re.compile(r"[A-Za-z0-9_\-/\\.|()$]+"),
}


class ExtensionEnvError(ValueError):
    pass


def find(root: Path = ROOT) -> Path | None:
    """The one top-level ``extension.env``, or None."""
    found = sorted(root.glob(f"*/{FILENAME}"))
    if len(found) > 1:
        raise ExtensionEnvError(f"more than one {FILENAME}: {', '.join(str(p) for p in found)}")
    return found[0] if found else None


def parse(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or key not in KEYS:
            raise ExtensionEnvError(f"line {number}: not an allowed KEY=value line")
        if key in values:
            raise ExtensionEnvError(f"line {number}: {key} is set twice")
        if not KEYS[key].fullmatch(value) or ".." in value:
            raise ExtensionEnvError(f"line {number}: {key} has a value that is not allowed")
        values[key] = value
    return values


def load(root: Path = ROOT) -> dict[str, str]:
    """Every key in ``KEYS``: the file's value, else empty."""
    path = find(root)
    values = parse(path.read_text()) if path is not None else {}
    if path is not None and values.get("DM_EXTENSION_DIR", path.parent.name) != path.parent.name:
        raise ExtensionEnvError("DM_EXTENSION_DIR must name the directory that holds the file")
    return {key: values.get(key, "") for key in KEYS}


def main(argv: list[str]) -> int:
    try:
        values = load(ROOT)
    except (ExtensionEnvError, OSError) as exc:
        print(f"::error::{FILENAME}: {exc}", file=sys.stderr)
        return 1
    lines = "".join(f"{key}={value}\n" for key, value in values.items())
    if argv == ["--print"]:
        sys.stdout.write(lines)
    elif len(argv) == 2 and argv[0] == "--get" and argv[1] in values:
        print(values[argv[1]])
    elif not argv:
        with open(os.environ["GITHUB_ENV"], "a") as env:
            env.write(lines)
        names = values["DM_EXTENSIONS"] or "none"
        print(f"extension tree: {values['DM_EXTENSION_DIR'] or 'none'}; extensions: {names}")
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
