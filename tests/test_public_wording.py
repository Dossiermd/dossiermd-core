"""Public files say what the code does, and cite nothing a reader of the public tree cannot open.

Regression guard for wording found in a pre-publication review: a README that said the
compose file publishes its ports on every interface, notes that code had not been built or
run, citations of design-document section numbers that are not in the repository, and
commands that name a ``master`` branch the public repository does not have.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

try:  # The private repository classifies each path; the public tree is all public.
    from scripts import check_publication_manifest as manifest
except ImportError:
    manifest = None

ROOT = Path(__file__).resolve().parents[1]

# Text files only; generated and vendored output is checked through its sources.
_TEXT = re.compile(r"\.(md|mdx|py|ts|tsx|kt|kts|swift|mjs|sh|toml|ya?ml|json)$")
_SKIP = re.compile(
    r"(\.gen\.ts|package-lock\.json|^openapi\.json|^app/export/viewer_assets/|^devdocs/docs/adr/)"
)

_FORBIDDEN = {
    "an admission that code was never built or run": re.compile(
        r"has not (yet )?been compiled|have not run (it|this)|Much of this Swift|"
        r"\*\*Ran:\*\*|Untested new (behaviour|wiring)|[Ll]ane[- ]owner"
    ),
    "a citation of an unpublished design document": re.compile(
        r"the design spec\b|§ ?\d+ items? \d|[Ss]pec 20\d\d-\d\d-\d\d|design 20\d\d-\d\d-\d\d"
    ),
    "a branch the public repository does not have": re.compile(r"origin/master"),
    "a note about who ran or compiled the code": re.compile(
        r"[Nn]ot (yet )?(compiled|executed) (here|on Linux|in this)|[Oo]wner-run|"
        r"source-authored|owed to the master|[Pp]roduct owner"
    ),
    "an internal plan or work label": re.compile(
        r"\bJob [A-H]\b|\bW\d-[A-Z]\b|\bNEW-[A-Z]\d|\bStream \d\d\b|[Rr]oadmap \d|"
        r"\b[Ss]pec [A-Z]\d+\b|\(frame \d+\)|\(A1[34]\.\d+\)"
    ),
}


# The pre-push hook falls back to an older clone's origin/master; the secret-scan test drives
# the workflow with whatever base branch a repository happens to have.
_OLD_BRANCH_OK = {"scripts/hooks/check-pushed-migrations.sh", "tests/test_secret_scan_workflow.py"}


def _public_paths() -> list[str]:
    if manifest is None:
        out = subprocess.run(
            ["git", "ls-files"],  # noqa: S607 — git from PATH
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return out.splitlines()
    lists = manifest.load(manifest.MANIFEST.read_text(encoding="utf-8"))
    classes, _ = manifest.check(lists, manifest.tracked_paths())
    return [path for path, found in classes.items() if found == "public"]


def _public_text_files() -> list[str]:
    return sorted(path for path in _public_paths() if _TEXT.search(path) and not _SKIP.search(path))


def test_public_files_carry_no_internal_wording() -> None:
    found: list[str] = []
    for path in _public_text_files():
        if path == "tests/test_public_wording.py":
            continue
        file = ROOT / path
        if not file.is_file():
            continue
        text = file.read_text(encoding="utf-8", errors="replace")
        for why, pattern in _FORBIDDEN.items():
            for match in pattern.finditer(text):
                if why.startswith("a branch") and path in _OLD_BRANCH_OK:
                    continue
                line = text.count("\n", 0, match.start()) + 1
                found.append(f"{path}:{line}: {why}: {match.group(0)!r}")
    assert not found, "\n".join(found)


def test_readme_describes_the_compose_port_binding() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    published = re.findall(r'^\s+- "([^"]+:\d+:\d+)"', compose, re.MULTILINE)
    assert published, "docker-compose.yml publishes no ports?"
    assert all(entry.startswith("127.0.0.1:") for entry in published), published
    assert "every** network interface" not in readme
    assert "binds ports 7400 to 7402 to\n  `127.0.0.1` only" in readme
