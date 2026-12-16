"""Optional owner prerequisites, independent of the PG/Redis foundation gate."""

import os
import subprocess
from pathlib import Path

import pytest

from parser_runner.runtime import _ENV, DOCKER

OPTIONAL_PREREQUISITE = "s04_e1_optional_prerequisite"


def unavailable_prerequisite(request, reason, *, required):
    if required:
        pytest.fail(reason, pytrace=False)
    # Only an intentional setup refusal may be exempted by the strict hook.
    # Other skips, xfails, failures and teardown errors retain their old gate.
    request.node.user_properties.append((OPTIONAL_PREREQUISITE, reason))
    pytest.skip(reason)


def runtime_prerequisite():
    if not os.environ.get("DM_TEST_RESTORE_RUNNER_IMAGE"):
        return "restore runtime absent: stage immutable DM_TEST_RESTORE_RUNNER_IMAGE"
    controllers = Path("/sys/fs/cgroup/cgroup.controllers")
    if not controllers.is_file() or not {"cpu", "memory", "pids"} <= set(
        controllers.read_text().split()
    ):
        return "restore runtime absent: requires Linux cgroup v2 with cpu/memory/pids"
    try:
        result = subprocess.run(  # noqa: S603 -- fixed, read-only local runtime probe
            [DOCKER, "info", "--format", "{{.CgroupVersion}} {{json .SecurityOptions}}"],
            capture_output=True,
            text=True,
            timeout=10,
            env=_ENV,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "restore runtime absent: requires dedicated C1 Docker daemon"
    if (
        result.returncode
        or not result.stdout.startswith("2 ")
        or "userns" not in result.stdout
        or "seccomp" not in result.stdout
    ):
        return "restore runtime absent: requires accessible C1 userns/seccomp/cgroup-v2 daemon"
    try:
        image = subprocess.run(  # noqa: S603 -- read-only inspect; never pulls an image
            [
                DOCKER,
                "image",
                "inspect",
                "--format",
                "{{.Id}}",
                "--",
                os.environ["DM_TEST_RESTORE_RUNNER_IMAGE"],
            ],
            capture_output=True,
            text=True,
            timeout=10,
            env=_ENV,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "restore runtime absent: cannot inspect locally staged immutable image"
    if image.returncode:
        return "restore runtime absent: configured immutable image is not staged locally"
    return None


def require_runtime(request, *, required=False):
    if reason := runtime_prerequisite():
        unavailable_prerequisite(
            request,
            reason + "; set DM_TEST_REQUIRE_RESTORE_RUNTIME=1 to require acceptance",
            required=required or bool(os.environ.get("DM_TEST_REQUIRE_RESTORE_RUNTIME")),
        )


@pytest.fixture
def restore_runtime(request, monkeypatch):
    from tests.runtime_trace import trace_runtime

    require_runtime(request)
    trace_runtime(monkeypatch)
