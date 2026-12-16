"""Missing owner facilities skip loudly; explicit requirements never skip."""

from types import SimpleNamespace

import pytest

from tests.restore_prerequisites import (
    OPTIONAL_PREREQUISITE,
    require_runtime,
    runtime_prerequisite,
)
from tests.test_backup_corpus_runtime import recovery_corpus


@pytest.mark.parametrize("required", ["", "1", "true"])
def test_missing_runtime_only_fails_when_explicitly_required(monkeypatch, required):
    monkeypatch.delenv("DM_TEST_RESTORE_RUNNER_IMAGE", raising=False)
    monkeypatch.setenv("DM_TEST_REQUIRE_RESTORE_RUNTIME", required)
    request = SimpleNamespace(node=SimpleNamespace(user_properties=[]))
    outcome = pytest.fail.Exception if required else pytest.skip.Exception
    with pytest.raises(
        (pytest.fail.Exception, pytest.skip.Exception),
        match="restore runtime absent.*DM_TEST_RESTORE_RUNNER_IMAGE",
    ) as result:
        require_runtime(request)
    assert isinstance(result.value, outcome)
    assert bool(request.node.user_properties) is not bool(required)


def test_configured_image_without_restore_runtime_is_an_absent_prerequisite(monkeypatch):
    import subprocess

    monkeypatch.setenv("DM_TEST_RESTORE_RUNNER_IMAGE", "sha256:" + "a" * 64)

    def absent(*args, **kwargs):
        raise OSError("no dedicated daemon")

    monkeypatch.setattr(subprocess, "run", absent)
    assert "restore runtime absent" in runtime_prerequisite()


def test_configured_image_must_be_staged_locally(monkeypatch):
    from tests import restore_prerequisites

    monkeypatch.setenv("DM_TEST_RESTORE_RUNNER_IMAGE", "sha256:" + "a" * 64)
    monkeypatch.setattr(
        restore_prerequisites,
        "Path",
        lambda _: SimpleNamespace(is_file=lambda: True, read_text=lambda: "cpu memory pids"),
    )

    def local_probe(argv, **kwargs):
        if argv[1] == "info":
            return SimpleNamespace(returncode=0, stdout='2 ["userns", "seccomp"]')
        return SimpleNamespace(returncode=1, stdout="")

    monkeypatch.setattr(restore_prerequisites.subprocess, "run", local_probe)
    assert runtime_prerequisite() == (
        "restore runtime absent: configured immutable image is not staged locally"
    )


def test_ci_environment_requires_actual_runtime_acceptance(monkeypatch):
    from pathlib import Path

    import yaml

    environment = yaml.safe_load(Path(".github/workflows/backend-pg-security.yml").read_text())[
        "jobs"
    ]["shard"]["env"]
    monkeypatch.delenv("DM_TEST_RESTORE_RUNNER_IMAGE", raising=False)
    monkeypatch.delenv("DM_TEST_REQUIRE_RESTORE_RUNTIME", raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    request = SimpleNamespace(node=SimpleNamespace(user_properties=[]))
    with pytest.raises(
        (pytest.fail.Exception, pytest.skip.Exception), match="restore runtime absent"
    ) as result:
        require_runtime(request)
    assert isinstance(result.value, pytest.fail.Exception)


@pytest.mark.parametrize("version", ["v1", "v2", "largest"])
def test_strict_pg_selection_does_not_require_absent_corpus(monkeypatch, tmp_path, version):
    monkeypatch.setenv("DM_TEST_FROZEN_BACKUP_CORPUS", str(tmp_path))
    monkeypatch.setenv("DM_TEST_LARGEST_BACKUP_CORPUS", str(tmp_path))
    for flag in (
        "DM_TEST_REQUIRE_BACKUP_CORPUS",
        "DM_TEST_REQUIRE_FROZEN_BACKUP_CORPUS",
        "DM_TEST_REQUIRE_LARGEST_BACKUP_CORPUS",
    ):
        monkeypatch.delenv(flag, raising=False)
    request = SimpleNamespace(
        config=SimpleNamespace(getoption=lambda _: True),
        node=SimpleNamespace(user_properties=[]),
    )
    with pytest.raises(pytest.skip.Exception, match="corpus input is absent"):
        recovery_corpus.__wrapped__(version, request)
    assert OPTIONAL_PREREQUISITE in dict(request.node.user_properties)
