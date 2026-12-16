"""The public Docker files run the core on their own (ADR-0063).

A self-hoster builds from the exported public tree, which holds none of the private directories
below. A COPY or bind mount of one fails there, and a default that loads the hosted extension
stops the api. The hosted stack adds those parts in its own compose overlay.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from tests.edition import extension_tests

ROOT = Path(__file__).resolve().parents[1]
# The private directories, named beside the hosted tests; the public tree holds none of them.
try:
    PRIVATE = extension_tests().PRIVATE_DIRS
except ImportError:
    PRIVATE = ()


def _private(path: str) -> bool:
    path = path.removeprefix("./")
    return path in {p.rstrip("/") for p in PRIVATE} or path.startswith(PRIVATE)


def test_dockerfile_copies_no_private_path() -> None:
    for line in (ROOT / "Dockerfile").read_text().splitlines():
        if not line.startswith(("COPY ", "ADD ")) or "--from=" in line:
            continue
        sources = line.split()[1:-1]
        assert not [s for s in sources if _private(s)], line


def test_compose_mounts_and_builds_no_private_path() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    for name, service in compose["services"].items():
        for volume in service.get("volumes", []):
            source = (
                volume.split(":", 1)[0] if isinstance(volume, str) else volume.get("source", "")
            )
            assert not _private(source), f"{name}: {volume}"
        build = service.get("build")
        if isinstance(build, dict):
            assert not _private(build.get("context", ".")), name
            assert not _private(build.get("dockerfile", "")), name
            assert not build.get("additional_contexts"), name


def test_compose_runs_the_core_by_default() -> None:
    text = (ROOT / "docker-compose.yml").read_text()
    assert re.search(r"^\s*DM_EXTENSIONS: \$\{DM_EXTENSIONS-\}$", text, re.M)
