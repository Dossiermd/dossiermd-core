"""`--shard K/N`: run only the tests that belong to shard K of N (the backend CI matrix).

Load it with `-p tests.ci_shard`. A test's shard comes from a hash of its node id alone, so it
never depends on what else was selected: a marker filter, a file subset or the retry wrapper's
`--last-failed` rerun (scripts/ci_pytest_retry.py) leaves every test in the same shard. A
round-robin over the collected order would move tests between shards whenever the selection
changed, and the rerun would drop the very tests that failed. crc32, not hash(): Python salts
str hashes per process, and every xdist worker must agree.
"""

from __future__ import annotations

import re
import zlib

import pytest

_SHARD = re.compile(r"([1-9][0-9]*)/([1-9][0-9]*)")


def shard_of(nodeid: str, total: int) -> int:
    """1-based shard of a test node id."""
    return zlib.crc32(nodeid.encode()) % total + 1


def parse(value: str) -> tuple[int, int]:
    match = _SHARD.fullmatch(value)
    if not match or int(match[1]) > int(match[2]):
        raise pytest.UsageError(f"--shard must be K/N with 1 <= K <= N, not {value!r}")
    return int(match[1]), int(match[2])


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--shard", default=None, metavar="K/N", help="run only the tests in shard K of N"
    )


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    value = config.getoption("--shard")
    if value is None:
        return
    k, n = parse(value)
    keep: list[pytest.Item] = []
    drop: list[pytest.Item] = []
    for item in items:
        (keep if shard_of(item.nodeid, n) == k else drop).append(item)
    if drop:
        config.hook.pytest_deselected(items=drop)
    items[:] = keep
