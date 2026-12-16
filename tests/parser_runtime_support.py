"""Required-runtime pytest guard. No fallback from runtime proof to unit transports."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

selected = set()
nonpasses = set()
required = False
# A shard (--security-shard) holds 1/N of the selection, so "some parser_runtime test was
# selected" is a whole-selection check made by tests/security_foundation_merge.py instead.
sharded = False


def addoption(parser):
    parser.addoption("--require-parser-runtime", action="store_true", default=False)


def prerequisite() -> str | None:
    if not Path("/sys/fs/cgroup/cgroup.controllers").is_file():
        return "requires Linux cgroup v2"
    try:
        result = subprocess.run(
            ["/usr/bin/docker", "info", "--format", "{{.CgroupVersion}} {{json .SecurityOptions}}"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env={
                "PATH": "/usr/bin:/bin",
                "DOCKER_HOST": "unix:///run/dossiermd-parser-engine/docker.sock",
            },
        )
    except (OSError, subprocess.TimeoutExpired):
        return "requires local dedicated Docker daemon"
    if result.returncode or not result.stdout.startswith("2 ") or "userns" not in result.stdout:
        return "requires accessible userns-remapped cgroup-v2 Docker daemon"
    if not os.environ.get("DM_TEST_PARSER_IMAGE") or not os.environ.get(
        "DM_TEST_PARSER_PROBE_IMAGE"
    ):
        return (
            "requires locally built immutable DM_TEST_PARSER_IMAGE and DM_TEST_PARSER_PROBE_IMAGE"
        )
    return None


def configure(config):
    global required, sharded
    required = config.getoption("--require-parser-runtime")
    sharded = config.getoption("--security-shard", None) is not None
    selected.clear()
    nonpasses.clear()
    if required and (error := prerequisite()):
        raise pytest.UsageError(error)


def collection_finish(session):
    selected.update(
        item.nodeid for item in session.items if item.get_closest_marker("parser_runtime")
    )
    if required and not selected and not sharded:
        raise pytest.UsageError("Parser runtime requires selected parser_runtime tests")


def logreport(report):
    if report.nodeid in selected and (not report.passed or hasattr(report, "wasxfail")):
        nonpasses.add(report.nodeid)


def sessionfinish(session):
    if required:
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        if reporter:
            reporter.write_line(f"Parser runtime groups: parser_runtime={len(selected)}")
        if nonpasses or (not selected and not sharded):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
