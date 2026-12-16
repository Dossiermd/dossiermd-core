"""The operator console's unit runner (web/vitest.operator.config.ts).

It executes the ADMIN source with web's installed copies of the console's runtime
dependencies, because Testing Library (installed only in web/) requires web's react-dom:
two React copies break hooks. That is only sound while both lockfiles pin identical
versions, so a split fails here instead of silently testing a different console.
"""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Every package the runner resolves from web/ for admin source, plus React's scheduler.
SHARED_RUNTIME = (
    "react",
    "react-dom",
    "react-router",
    "react-router-dom",
    "lucide-react",
    "scheduler",
)


def _locked(package_dir: str) -> dict[str, str]:
    packages = json.loads((ROOT / package_dir / "package-lock.json").read_text())["packages"]
    return {name: packages[f"node_modules/{name}"]["version"] for name in SHARED_RUNTIME}


@pytest.mark.parametrize("name", SHARED_RUNTIME)
def test_web_and_admin_lock_the_same_console_runtime(name):
    assert _locked("web")[name] == _locked("admin")[name], name


def test_the_runner_maps_exactly_those_packages_to_web():
    config = (ROOT / "web/vitest.operator.config.ts").read_text()
    mapped = re.search(r"find: /\^\(([a-z|-]+)\)\(\\/\.\*\)\?\$/", config)
    assert mapped, "the runner must alias the console runtime to web's copies"
    assert set(mapped[1].split("|")) | {"scheduler"} == set(SHARED_RUNTIME)
