"""Host checks for provisioned recovery inputs and their strict-lane selection."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_backup_corpus_runtime import largest_corpus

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


def test_missing_corpus_skips_loudly_unless_required(monkeypatch, tmp_path):
    monkeypatch.setenv("DM_TEST_LARGEST_BACKUP_CORPUS", str(tmp_path / "missing"))
    monkeypatch.delenv("DM_TEST_REQUIRE_BACKUP_CORPUS", raising=False)
    with pytest.raises(pytest.skip.Exception, match="corpus.*absent"):
        largest_corpus()
    monkeypatch.setenv("DM_TEST_REQUIRE_BACKUP_CORPUS", "1")
    with pytest.raises(pytest.fail.Exception, match="corpus.*absent"):
        largest_corpus()


def test_provisioned_corrupt_corpus_never_skips(monkeypatch, tmp_path):
    monkeypatch.setenv("DM_TEST_LARGEST_BACKUP_CORPUS", str(tmp_path))
    (tmp_path / "expected.json").write_text("not JSON")
    (tmp_path / "backup.zip").write_bytes(b"{}")
    with pytest.raises(ValueError):
        largest_corpus()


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
        largest_corpus()
