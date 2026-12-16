"""tests/ci_shard.py: `--shard K/N` splits the suite with no gap and no overlap, stably."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.ci_shard import parse, shard_of

ROOT = Path(__file__).resolve().parent.parent

SAMPLE = """
import pytest

@pytest.mark.parametrize("n", range(40))
def test_case(n):
    assert n != 7
"""


def _run(tmp_path: Path, *args: str) -> tuple[int, set[str]]:
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    out = subprocess.run(  # noqa: S603 — our own interpreter and pytest
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "tests.ci_shard",
            "-p",
            "no:randomly",
            "-o",
            "addopts=",
            "-rA",
            *args,
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    ran = {
        line.split()[1]
        for line in out.stdout.splitlines()
        if line.startswith(("PASSED ", "FAILED "))
    }
    return out.returncode, ran


def test_shards_cover_the_suite_once(tmp_path):
    (tmp_path / "test_sample.py").write_text(SAMPLE)
    shards = [_run(tmp_path, "--shard", f"{k}/3")[1] for k in (1, 2, 3)]
    everything = _run(tmp_path)[1]
    assert len(everything) == 40
    assert set().union(*shards) == everything
    assert sum(len(shard) for shard in shards) == 40
    assert all(shards), "a shard of 40 tests came out empty"


def test_a_test_keeps_its_shard_when_the_selection_changes(tmp_path):
    # The retry wrapper reruns `--last-failed` with the same --shard: the failed test must
    # still be selected, whatever else the rerun leaves out.
    (tmp_path / "test_sample.py").write_text(SAMPLE)
    failing = "test_sample.py::test_case[7]"
    k = shard_of(failing, 3)
    code, ran = _run(tmp_path, "--shard", f"{k}/3")
    assert code == 1 and failing in ran
    code, rerun = _run(
        tmp_path, "--shard", f"{k}/3", "--last-failed", "--last-failed-no-failures", "none"
    )
    assert code == 1 and rerun == {failing}
    filtered = _run(tmp_path, "--shard", f"{k}/3", "-k", "case[7] or case[8]")[1]
    assert filtered == {n for n in ran if n.endswith(("[7]", "[8]"))}


def test_shard_values_are_checked():
    assert parse("2/4") == (2, 4)
    for bad in ("0/4", "5/4", "4", "a/b", "1/0"):
        with pytest.raises(pytest.UsageError):
            parse(bad)
