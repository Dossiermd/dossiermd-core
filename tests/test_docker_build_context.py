"""The repo-root Docker builds can see every file they COPY.

Hosted CI does not build the edge or parser-runner images on pull requests, so a path the
shared `.dockerignore` drops, or a web import from outside `web/` that the edge web stage
never copies, only fails at ship time. These checks read the files statically.
"""

from __future__ import annotations

import re
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Dockerfiles built with the repo root as their context (so `.dockerignore` applies).
ROOT_CONTEXT_DOCKERFILES = (
    "Dockerfile",
    "ai/Dockerfile",
    "deploy/parser-runner/Dockerfile",
    "restore_runner/Dockerfile",
)


def _rules() -> list[tuple[bool, str]]:
    rules = []
    for line in (ROOT / ".dockerignore").read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        rules.append((negated, line.lstrip("!").strip("/")))
    return rules


def _matches(pattern: str, path: str) -> bool:
    pat, parts = pattern.split("/"), path.split("/")
    if pat[0] == "**":
        return fnmatchcase(parts[-1], pat[1])
    return len(pat) == len(parts) and all(
        fnmatchcase(p, q) for p, q in zip(parts, pat, strict=True)
    )


def test_the_ignore_file_uses_only_patterns_this_matcher_understands():
    # `_matches` reads `**` only as a leading `**/<segment>`; any other `**` form would be
    # silently misread, so it fails here instead.
    for _, pattern in _rules():
        segments = pattern.split("/")
        if "**" in pattern:
            assert len(segments) == 2 and segments[0] == "**" and "**" not in segments[1], pattern


def _excluded(path: str, rules: list[tuple[bool, str]]) -> bool:
    parts = path.strip("/").split("/")
    prefixes = ["/".join(parts[: i + 1]) for i in range(len(parts))]
    excluded = False
    for negated, pattern in rules:
        if any(_matches(pattern, prefix) for prefix in prefixes):
            excluded = not negated
    return excluded


def _copy_sources(dockerfile: str) -> list[str]:
    sources = []
    for line in (ROOT / dockerfile).read_text().splitlines():
        if not line.startswith("COPY "):
            continue
        args = [a for a in line.split()[1:] if not a.startswith("--")]
        if any(a.startswith("--from=") for a in line.split()[1:]):
            continue
        sources.extend(args[:-1])
    return sources


def test_the_ignore_matcher_reads_the_rules_as_docker_does():
    rules = [
        (False, "tests"),
        (True, "tests/fixtures"),
        (False, "**/node_modules"),
        (False, "*.html"),
    ]
    assert _excluded("tests/parser_probe_worker.py", rules)
    assert not _excluded("tests/fixtures/connection_codes_v1.json", rules)
    assert _excluded("web/node_modules/react", rules)
    assert _excluded("index.html", rules)
    assert not _excluded("web/index.html", rules)


def test_the_api_image_carries_every_top_level_package_that_app_imports():
    # app/ imports parser_runner.* and restore_runner.* at module scope. An image that COPYs
    # only app/ dies in uvicorn's import ("No module named 'parser_runner'"), which a source
    # checkout never shows and the browser gates see only as an unhealthy api container.
    packages = {
        p.parent.name for p in ROOT.glob("*/__init__.py") if p.parent.name not in {"app", "tests"}
    }
    imported = set()
    for file in (ROOT / "app").rglob("*.py"):
        for match in re.finditer(r"^\s*(?:from|import)\s+(\w+)", file.read_text(), re.MULTILINE):
            if match.group(1) in packages:
                imported.add(match.group(1))
    assert {"parser_runner", "restore_runner"} <= imported
    copied = {s.strip("./").split("/")[0] for s in _copy_sources("Dockerfile")}
    assert imported <= copied, sorted(imported - copied)


def test_every_root_context_copy_source_is_in_the_build_context():
    rules = _rules()
    missing = [
        f"{dockerfile}: {source}"
        for dockerfile in ROOT_CONTEXT_DOCKERFILES
        for source in _copy_sources(dockerfile)
        if _excluded(source, rules)
    ]
    assert not missing, missing
