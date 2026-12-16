"""Host checks for provisioned recovery inputs and their strict-lane selection."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_backup_corpus_runtime import frozen_corpus

ROOT = Path(__file__).resolve().parents[1]


def test_strict_marker_expression_selects_every_recovery_node():
    listed = ROOT / "tests/fixtures/backup_corpus/recovery-nodes.txt"
    nodes = {line for line in listed.read_text().splitlines() if line and not line.startswith("#")}
    result = subprocess.run(  # noqa: S603 -- fixed local pytest, reviewed recovery-node list
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-W",
            "ignore",
            "--collect-only",
            "-m",
            "pg_race or foundation_redis or security_foundation",
            *sorted({node.split("::")[0] for node in nodes}),
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    selected = {line.strip() for line in result.stdout.splitlines() if line.startswith("tests/")}
    assert selected == nodes, (
        f"recovery nodes missing from strict selection: {sorted(nodes - selected)}"
    )


@pytest.mark.parametrize(
    "version,variable",
    [
        ("v1", "DM_TEST_FROZEN_BACKUP_CORPUS"),
        ("v2", "DM_TEST_FROZEN_BACKUP_CORPUS"),
        ("largest", "DM_TEST_LARGEST_BACKUP_CORPUS"),
    ],
)
def test_genuinely_missing_corpus_skips_loudly_unless_required(
    version, variable, monkeypatch, tmp_path
):
    monkeypatch.setenv(variable, str(tmp_path / "missing"))
    for flag in [
        "DM_TEST_REQUIRE_BACKUP_CORPUS",
        "DM_TEST_REQUIRE_FROZEN_BACKUP_CORPUS",
        "DM_TEST_REQUIRE_LARGEST_BACKUP_CORPUS",
    ]:
        monkeypatch.delenv(flag, raising=False)
    with pytest.raises(pytest.skip.Exception, match="corpus.*absent"):
        frozen_corpus(version)
    monkeypatch.setenv("DM_TEST_REQUIRE_BACKUP_CORPUS", "1")
    with pytest.raises(pytest.fail.Exception, match="corpus.*absent"):
        frozen_corpus(version)


@pytest.mark.parametrize(
    "version,flag",
    [
        ("v1", "DM_TEST_REQUIRE_FROZEN_BACKUP_CORPUS"),
        ("largest", "DM_TEST_REQUIRE_LARGEST_BACKUP_CORPUS"),
    ],
)
@pytest.mark.parametrize("required_value", ["1", "true"])
def test_individual_required_flag_fails_on_absent_input(
    version, flag, required_value, monkeypatch, tmp_path
):
    monkeypatch.setenv("DM_TEST_FROZEN_BACKUP_CORPUS", str(tmp_path))
    monkeypatch.setenv("DM_TEST_LARGEST_BACKUP_CORPUS", str(tmp_path))
    monkeypatch.setenv(flag, required_value)
    with pytest.raises(pytest.fail.Exception, match="corpus.*absent"):
        try:
            frozen_corpus(version)
        except pytest.skip.Exception:
            raise AssertionError("a required corpus must fail, never skip") from None


def test_provisioned_corrupt_corpus_never_skips(monkeypatch, tmp_path):
    monkeypatch.setenv("DM_TEST_FROZEN_BACKUP_CORPUS", str(tmp_path))
    (tmp_path / "expected.json").write_text("not JSON")
    (tmp_path / "v1.json").write_text("{}")
    with pytest.raises(ValueError):
        frozen_corpus("v1")


def test_strict_requirement_fails_without_an_environment_flag(monkeypatch, tmp_path):
    monkeypatch.setenv("DM_TEST_FROZEN_BACKUP_CORPUS", str(tmp_path))
    with pytest.raises(pytest.fail.Exception, match="corpus.*absent"):
        frozen_corpus("v1", required=True)


def test_largest_recovery_refuses_a_downsized_control_as_release_evidence(monkeypatch, tmp_path):
    import hashlib

    monkeypatch.setenv("DM_TEST_LARGEST_BACKUP_CORPUS", str(tmp_path))
    raw = b"synthetic downsized control"
    (tmp_path / "backup.zip").write_bytes(raw)
    (tmp_path / "expected.json").write_text(
        json.dumps(
            dict(
                configured_support_ceiling={"max_decoded_bytes": 1024},
                sha256=hashlib.sha256(raw).hexdigest(),
            )
        )
    )
    with pytest.raises(AssertionError, match="production-profile corpus"):
        frozen_corpus("largest")
