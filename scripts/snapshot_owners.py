#!/usr/bin/env python3
"""Attribute every CHANGED Roborazzi golden to the test class that captures it.

Without this script no screen→golden-owner map exists, so a change to shared copy or a shell
rule re-records the author's class and not the other classes that capture the same screen — and a
reviewer looking at `app/src/test/snapshots/` can be looking at a screen that no longer exists.
This builds the map from the test sources, so a golden that moved is attributed to a class
instead of guessed at.

Also the honest instrument for a timezone/clock change: `verifyRoborazziDebug` will NOT find those
(a one-hour clock difference is 0.025–0.111% of a 412×900 frame, under Roborazzi's 1% threshold).
Record, then run this.

    ./gradlew :app:recordRoborazziDebug
    python3 scripts/snapshot_owners.py

Matching is deliberately loose. Names are built three ways — a literal at the `capture*` call, a
literal passed to a per-file `render("…")` helper, and an interpolated stem
(`captureDialog("confirm-hierarchy-$suffix")`) — so instead of parsing the call sites, every
quoted string in a test file is taken as a candidate stem and a golden is attributed to any file
holding a stem it starts with. The longest stem wins, which keeps `audit-redesign-large-text`
away from a file that only mentions `audit-redesign`. A golden no file claims prints as
`?unattributed`, which is itself worth looking at.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys

GIT = shutil.which("git") or "/usr/bin/git"

ROOT = subprocess.run(  # noqa: S603 - fixed argv, no shell, no user input
    [GIT, "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True
).stdout.strip()
TESTS = os.path.join(ROOT, "android/app/src/test/java")
SNAPSHOTS = "android/app/src/test/snapshots"

# A golden name is kebab-case and long enough not to be an ordinary UI string.
STEM = re.compile(r'"([a-z0-9]+(?:-[a-z0-9]+){1,})(?:-?\$|")')


def stems() -> dict[str, set[str]]:
    """Candidate golden-name stems per test file."""
    found: dict[str, set[str]] = {}
    for dirpath, _, files in os.walk(TESTS):
        for name in files:
            if not name.endswith(".kt"):
                continue
            with open(os.path.join(dirpath, name)) as handle:
                for match in STEM.finditer(handle.read()):
                    found.setdefault(name[:-3], set()).add(match.group(1))
    return found


def main() -> int:
    changed = subprocess.run(  # noqa: S603 - fixed argv, no shell, no user input
        [GIT, "-C", ROOT, "diff", "--name-only", "--", SNAPSHOTS],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    if not changed:
        print("no golden changed")
        return 0

    by_file = stems()
    by_owner: dict[str, list[str]] = {}
    for path in changed:
        golden = os.path.basename(path)[:-4]
        best: list[tuple[int, str]] = []
        for owner, candidates in by_file.items():
            match = max((len(c) for c in candidates if golden.startswith(c)), default=0)
            if match:
                best.append((match, owner))
        if best:
            top = max(m for m, _ in best)
            owners = sorted(owner for m, owner in best if m == top)
        else:
            owners = ["?unattributed"]
        for owner in owners:
            by_owner.setdefault(owner, []).append(golden)

    for owner in sorted(by_owner):
        names = sorted(by_owner[owner])
        print(f"{len(names):4d}  {owner}")
        for name in names:
            print(f"          {name}")
    print(f"\ntotal changed PNGs: {len(changed)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
