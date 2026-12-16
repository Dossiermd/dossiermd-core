"""Country-policy checks stay collectable without Node and fail closed in their CI gate."""

from __future__ import annotations

import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NODE_TESTS = (
    "test_real_generator_",
    "test_check_never_consults_runtime_locale_data",
    "test_refresh_refuses_unpinned_toolchain_without_writing",
)


@pytest.mark.parametrize("required", [False, True], ids=["optional", "required"])
def test_country_policy_checks_without_node(tmp_path: Path, required: bool) -> None:
    report = tmp_path / "results.xml"
    env = {**os.environ, "PATH": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("DM_TEST_REQUIRE_NODE", None)
    if required:
        env["DM_TEST_REQUIRE_NODE"] = "1"
    result = subprocess.run(  # noqa: S603 — fixed local pytest module, no shell
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-W",
            "ignore",
            f"--junitxml={report}",
            "tests/test_country_format_twins.py",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    output = result.stdout + result.stderr
    assert result.returncode == (1 if required else 0), output
    cases = ET.parse(report).findall(".//testcase")  # noqa: S314 — locally generated pytest report
    node_cases = [case for case in cases if case.attrib["name"].startswith(NODE_TESTS)]
    python_cases = [case for case in cases if not case.attrib["name"].startswith(NODE_TESTS)]
    assert len(node_cases) == 12, output
    assert len(python_cases) == 21, output
    assert all(len(case) == 0 for case in python_cases), output
    for case in node_cases:
        outcome = case.find("error" if required else "skipped")
        assert outcome is not None, output
        assert "Node" in outcome.attrib["message"]
        assert "DM_TEST_REQUIRE_NODE=1" in outcome.attrib["message"]
