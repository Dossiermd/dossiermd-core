"""Decide whether a pull request can change what the running app does.

The CI workflow (.github/workflows/ci.yml) asks this before its browser lanes, which start the
whole app (the built-browser journeys and the browser session policy). Those lanes have no path
scope of their own, so a pull request that only touched the docs site, the
phone apps or a Markdown file paid for every one of them.

Input: the changed paths on stdin, one per line. Output on stdout: ``app=true`` or ``app=false``.

``app=false`` only when EVERY changed path is on the inert list below; anything else, and an empty
list, says ``app=true``. Deliberately narrow: a wrongly skipped lane lets a broken app merge, a
wrongly run one costs minutes. Stdlib only: CI runs it before Python is set up. Pinned by
tests/test_ci_changes.py.
"""

from __future__ import annotations

import re
import sys

INERT = re.compile(
    r"^(devdocs/"
    r"|android/"
    r"|ios/"
    r"|[^\n]*\.md$"
    r"|\.github/ISSUE_TEMPLATE/"
    r"|\.github/scripts/cla[^/]*$"
    r"|\.github/workflows/(cla|docs-pages|sast|security|image-scan|publish-release|catalog-releases"
    r"|cache-warm|ios[^/]*)\.yml$"
    r")"
)


def app_changed(changed: list[str]) -> bool:
    paths = [path for path in changed if path]
    return not paths or not all(INERT.match(path) for path in paths)


def main() -> int:
    print(f"app={'true' if app_changed(sys.stdin.read().splitlines()) else 'false'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
