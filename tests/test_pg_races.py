"""Strict selection unit tests and real PostgreSQL interleaving regressions."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import delete, select, text

from app.models import Family
from app.security.locks import acquire_family_crypto_lock
from tests.edition import HOSTED_EXTENSION
from tests.pg_races import Checkpoint, PgRaceHarness, validate_database_url

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "sqlite+aiosqlite:///:memory:",
        "nonsense",
        "postgresql://user:secret@host/db",
        "postgresql+asyncpg://",
        "postgresql+asyncpg://host",
    ],
)
def test_only_explicit_disposable_asyncpg_urls_are_accepted(url):
    with pytest.raises(ValueError) as error:
        validate_database_url(url)
    assert "secret" not in str(error.value)


def test_valid_url_is_returned_without_fallback(monkeypatch):
    monkeypatch.setenv("DM_DATABASE_URL", "postgresql+asyncpg://normal:secret@host/normal")
    with pytest.raises(ValueError):
        validate_database_url(None)
    assert validate_database_url("postgresql+asyncpg://host/disposable").database == "disposable"


def strict_run(tmp_path, body, *, env_change=None, probe="pass", extra="", selection=None, args=()):
    (tmp_path / "pytest.ini").write_text(
        "[pytest]\nmarkers =\n pg_race: race\n foundation_redis: redis\n"
    )
    (tmp_path / "conftest.py").write_text(
        "from tests.pg_races import pytest_addoption, pytest_configure, pytest_sessionstart, pytest_collection_finish, pytest_collectreport, pytest_runtest_logreport, pytest_runtest_protocol, pytest_sessionfinish, pytest_collection_modifyitems\n"
        "import tests.pg_races as foundation\n"
        "async def injected_probes(pg_url, redis_url):\n"
        + ("    return\n" if probe == "pass" else f"    raise RuntimeError({probe!r})\n")
        + "foundation.probe_stores = injected_probes\n"
        + "async def injected_migration_probe(url): return\n"
        + "foundation.probe_migration_store = injected_migration_probe\n"
        + "foundation.REQUIRED_MIGRATION_NODES = frozenset({'test_synthetic.py::test_race'})\n"
        + "foundation.REQUIRED_REPLAY_NODES = frozenset()\n"
        + "foundation._policy_inputs = lambda: (foundation.PolicyInputs('api', (), {}, {}, {}, {}), foundation.PolicyInputs('parser-runner', (), {}, {}, {}, {}))\n"
        + "foundation._required_file_regressions = lambda: ()\n"
        + extra
    )
    (tmp_path / "test_synthetic.py").write_text("import pytest\n" + body)
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""),
        "PYTHONDONTWRITEBYTECODE": "1",
        "DM_TEST_DATABASE_URL": "postgresql+asyncpg://host/disposable",
        "DM_TEST_REDIS_URL": "redis://host/15",
        "DM_TEST_MIGRATION_DATABASE_URL": "postgresql+asyncpg://host/migration",
        "DM_DATABASE_URL": "postgresql+asyncpg://normal/normal",
    }
    for key, value in (env_change or {}).items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return subprocess.run(  # noqa: S603 -- fixed pytest command, synthetic local inputs
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-W",
            "ignore",
            "-c",
            str(tmp_path / "pytest.ini"),
            str(tmp_path),
            "--require-security-foundation",
            *(["-m", selection] if selection else []),
            *args,
        ],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )


GOOD_GROUPS = """
@pytest.mark.pg_race
def test_race(): pass
@pytest.mark.foundation_redis
def test_redis(): pass
"""


@pytest.mark.parametrize("required", [False, True])
def test_strict_lane_allows_only_explicit_optional_restore_prerequisites(tmp_path, required):
    body = (
        GOOD_GROUPS
        + """
@pytest.mark.security_foundation
def test_optional(restore_runtime): raise AssertionError("runtime body ran without prerequisites")
"""
    )
    result = strict_run(
        tmp_path,
        body,
        extra="from tests.restore_prerequisites import restore_runtime\n",
        env_change={
            "DM_TEST_RESTORE_RUNNER_IMAGE": None,
            "DM_TEST_REQUIRE_RESTORE_RUNTIME": "1" if required else None,
        },
    )
    assert (result.returncode == 0) is not required, result.stdout + result.stderr
    assert "restore runtime absent" in result.stdout + result.stderr


@pytest.mark.parametrize("required", [False, True])
def test_strict_lane_corpus_requirement_is_explicit(tmp_path, required):
    body = (
        GOOD_GROUPS
        + """
@pytest.mark.security_foundation
@pytest.mark.parametrize("version", ["v1", "v2", "largest"])
def test_optional(version, recovery_corpus):
    raise AssertionError("recovery body ran without corpus inputs")
"""
    )
    result = strict_run(
        tmp_path,
        body,
        extra="from tests.test_backup_corpus_runtime import recovery_corpus\n",
        env_change={
            "DM_TEST_FROZEN_BACKUP_CORPUS": str(tmp_path / "absent"),
            "DM_TEST_LARGEST_BACKUP_CORPUS": str(tmp_path / "absent"),
            "DM_TEST_REQUIRE_BACKUP_CORPUS": "1" if required else None,
            "DM_TEST_REQUIRE_FROZEN_BACKUP_CORPUS": None,
            "DM_TEST_REQUIRE_LARGEST_BACKUP_CORPUS": None,
        },
    )
    assert (result.returncode == 0) is not required, result.stdout + result.stderr
    assert "corpus input is absent" in result.stdout + result.stderr


def test_strict_lane_succeeds_only_with_both_passing_marker_groups(tmp_path):
    result = strict_run(tmp_path, GOOD_GROUPS)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "change",
    [
        {"DM_TEST_DATABASE_URL": None},
        {"DM_TEST_DATABASE_URL": ""},
        {"DM_TEST_DATABASE_URL": "sqlite:///tmp"},
        {"DM_TEST_DATABASE_URL": "malformed"},
        {"DM_TEST_MIGRATION_DATABASE_URL": None},
        {"DM_TEST_MIGRATION_DATABASE_URL": "postgresql+asyncpg://different:secret@host/disposable"},
        {"DM_TEST_REDIS_URL": None},
        {"DM_TEST_REDIS_URL": ""},
        {"DM_TEST_REDIS_URL": "https://secret@host/"},
    ],
)
def test_strict_lane_refuses_bad_explicit_store_urls(tmp_path, change):
    result = strict_run(tmp_path, GOOD_GROUPS, env_change=change)
    assert result.returncode != 0
    assert "secret" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "body",
    [
        "def test_plain(): pass\n",
        "@pytest.mark.pg_race\ndef test_race(): pass\n",
        "@pytest.mark.foundation_redis\ndef test_redis(): pass\n",
        GOOD_GROUPS + "@pytest.mark.pg_race\ndef test_skip(): pytest.skip('no')\n",
        GOOD_GROUPS
        + "@pytest.mark.pg_race\n"
        + "@pytest.mark.xfail\ndef test_xfail(): assert False\n",
        GOOD_GROUPS + "@pytest.mark.pg_race\n" + "@pytest.mark.xfail\ndef test_xpass(): pass\n",
        GOOD_GROUPS + "@pytest.fixture\ndef skipped(): pytest.skip('setup')\n"
        "@pytest.mark.pg_race\ndef test_setup(skipped): pass\n",
        GOOD_GROUPS + "@pytest.fixture\ndef skipped():\n yield\n pytest.skip('teardown')\n"
        "@pytest.mark.foundation_redis\ndef test_teardown(skipped): pass\n",
    ],
)
def test_strict_lane_fails_on_absent_groups_and_every_nonpass_phase(tmp_path, body):
    result = strict_run(tmp_path, body)
    assert result.returncode != 0, result.stdout + result.stderr


def test_strict_lane_fails_closed_on_collection_skip(tmp_path):
    (tmp_path / "test_skipped.py").write_text(
        "import pytest\npytest.importorskip('s04_missing_module')\n"
    )
    result = strict_run(tmp_path, GOOD_GROUPS)
    assert result.returncode != 0


@pytest.mark.parametrize(
    "probe", ["unreachable postgresql", "alembic heads mismatch", "unreachable redis"]
)
def test_strict_lane_fails_closed_on_probe_failure_without_printing_dsns(tmp_path, probe):
    result = strict_run(
        tmp_path,
        GOOD_GROUPS,
        probe=probe,
        env_change={"DM_TEST_DATABASE_URL": "postgresql+asyncpg://test:hidden@host/db"},
    )
    assert result.returncode != 0
    assert "hidden" not in result.stdout + result.stderr


@pytest.mark.asyncio
async def test_checkpoint_requires_start_and_release():
    point = Checkpoint()
    task = asyncio.create_task(point.pause())
    try:
        await asyncio.sleep(0)
        assert not point.arrived.is_set()
        point.start.set()
        await asyncio.wait_for(point.arrived.wait(), 30)
        assert not task.done()
        point.release.set()
        await asyncio.wait_for(task, 30)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_watchdog_cancels_and_awaits_every_participant():
    harness = PgRaceHarness(None, watchdog_seconds=0.02)
    closed = set()

    async def stalled(label):
        try:
            await harness.checkpoint(label).pause()
        finally:
            closed.add(label)

    with pytest.raises(TimeoutError):
        await harness.run(lambda: stalled("a"), lambda: stalled("b"))
    assert closed == {"a", "b"}


@pytest.mark.asyncio
async def test_participant_failure_cancels_and_awaits_other_participants():
    harness = PgRaceHarness(None)
    entered, closed = asyncio.Event(), asyncio.Event()

    async def waiter():
        try:
            entered.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    async def failing():
        await entered.wait()
        raise RuntimeError("synthetic failure")

    with pytest.raises(RuntimeError, match="synthetic"):
        await harness.run(waiter, failing)
    assert closed.is_set()


async def seed_family(harness):
    family_id = uuid.uuid4()
    async with harness.observer() as session:
        session.add(Family(id=family_id, name="Synthetic family", storage_quota_bytes=0))
        await session.commit()
    return family_id


async def remove_family(harness, family_id):
    async with harness.observer() as session:
        await session.execute(delete(Family).where(Family.id == family_id))
        await session.commit()


async def committed_quota(harness, family_id):
    async with harness.observer() as session:
        return await session.scalar(
            select(Family.storage_quota_bytes).where(Family.id == family_id)
        )


async def run_increment_race(harness, family_id, *, first):
    pids = {}
    observer_pid = None
    points = {n: harness.checkpoint(n) for n in ("held", "waiter")}
    for point in points.values():
        point.start.set()
    second = "b" if first == "a" else "a"

    async def increment(label):
        async with harness.participant(label) as participant:
            pids[label] = participant.pid
            row = await participant.session.get(Family, family_id)
            if label == second:
                await points["waiter"].pause()
            await acquire_family_crypto_lock(participant.session, family_id, blocking=True)
            await participant.session.refresh(row)
            row.storage_quota_bytes += 1
            if label == first:
                await points["held"].pause()
            await participant.session.commit()

    async def holder():
        await increment(first)

    async def waiter():
        await points["held"].arrived.wait()
        await increment(second)

    async def coordinate():
        nonlocal observer_pid
        await points["waiter"].arrived.wait()
        points["waiter"].release.set()
        await harness.assert_blocked(pids[second], pids[first])
        async with harness.observer() as session:
            observer_pid = await session.scalar(text("SELECT pg_backend_pid()"))
        points["held"].release.set()

    await harness.run(holder, waiter, coordinate)
    return tuple(pids.values()), observer_pid


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["a", "b"])
async def test_real_lock_serializes_committed_updates(pg_race, first):
    family_id = await seed_family(pg_race)
    try:
        pids, observer_pid = await run_increment_race(pg_race, family_id, first=first)
        assert len(set(pids)) == 2
        assert observer_pid not in pids
        assert await committed_quota(pg_race, family_id) == 2
    finally:
        await remove_family(pg_race, family_id)


@pytest.mark.pg
@pytest.mark.pg_race
async def test_exception_rolls_back_and_releases_real_lock(pg_race):
    family_id = await seed_family(pg_race)
    held, fail = pg_race.checkpoint("held"), pg_race.checkpoint("fail")
    held.start.set()
    fail.start.set()
    pids = {}
    try:

        async def failing():
            async with pg_race.participant("failure") as p:
                pids["holder"] = p.pid
                await acquire_family_crypto_lock(p.session, family_id, blocking=True)
                row = await p.session.get(Family, family_id)
                row.storage_quota_bytes = 99
                await p.session.flush()
                held.arrived.set()
                await fail.pause()
                raise RuntimeError("synthetic failure")

        async def waiter():
            await held.arrived.wait()
            async with pg_race.participant("waiter") as p:
                pids["waiter"] = p.pid
                await acquire_family_crypto_lock(p.session, family_id, blocking=True)
                await asyncio.Event().wait()

        async def coordinate():
            while "waiter" not in pids:
                await asyncio.sleep(0)
            await pg_race.assert_blocked(pids["waiter"], pids["holder"])
            fail.release.set()

        with pytest.raises(RuntimeError, match="synthetic"):
            await pg_race.run(failing, waiter, coordinate)
        assert await committed_quota(pg_race, family_id) == 0
        async with pg_race.observer() as observer:
            for pid in pids.values():
                assert (
                    await observer.scalar(text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}) == []
                )
        async with pg_race.participant("later") as p:
            assert await acquire_family_crypto_lock(p.session, family_id)
    finally:
        await remove_family(pg_race, family_id)


@pytest.mark.pg
@pytest.mark.pg_race
async def test_real_watchdog_closes_transactions_and_reopened_session_sees_commit(pg_race):
    family_id = await seed_family(pg_race)
    try:

        async def stalled():
            async with pg_race.participant("stalled") as p:
                await acquire_family_crypto_lock(p.session, family_id, blocking=True)
                await pg_race.checkpoint("unreleased").pause()

        with pytest.raises(TimeoutError):
            await pg_race.run(stalled)
        async with pg_race.participant("reopened") as p:
            assert await acquire_family_crypto_lock(p.session, family_id)
            row = await p.session.get(Family, family_id)
            row.storage_quota_bytes += 1
            await p.session.commit()
        assert await committed_quota(pg_race, family_id) == 1
    finally:
        await remove_family(pg_race, family_id)


WORKER = """
import asyncio, os, sys, uuid
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app.models import Family
from app.security.locks import acquire_family_crypto_lock
async def main():
    engine = create_async_engine(os.environ['DM_TEST_DATABASE_URL'])
    try:
        async with async_sessionmaker(engine)() as session:
            fid = uuid.UUID(sys.argv[1])
            await acquire_family_crypto_lock(session, fid, blocking=True)
            row = await session.get(Family, fid)
            row.storage_quota_bytes += 1
            await session.commit()
            print('committed', flush=True)
            await asyncio.Event().wait()
    finally:
        await engine.dispose()
print('ready', flush=True)
if sys.stdin.readline() != 'increment\\n':
    raise SystemExit('expected increment command')
asyncio.run(main())
"""


@pytest.mark.pg
@pytest.mark.pg_race
async def test_worker_termination_and_restart_preserve_committed_increment(pg_race):
    family_id = await seed_family(pg_race)
    try:
        for _ in range(2):
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-u",
                "-c",
                WORKER,
                str(family_id),
                cwd=ROOT,
                env={**os.environ, "PYTHONPATH": str(ROOT)},
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                # Imports/process startup are liveness, outside the interleaving watchdog.
                assert await asyncio.wait_for(process.stdout.readline(), 60) == b"ready\n"

                async def increment(worker=process):
                    worker.stdin.write(b"increment\n")
                    await worker.stdin.drain()
                    assert await worker.stdout.readline() == b"committed\n"

                await pg_race.run(increment)
            finally:
                if process.returncode is None:
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 60)
                except (TimeoutError, asyncio.CancelledError):
                    if process.returncode is None:
                        process.kill()
                    await process.wait()
                    raise
        assert await committed_quota(pg_race, family_id) == 2
    finally:
        await remove_family(pg_race, family_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("revisions", [(), ("old",), ("a",), ("a", "b", "unknown")])
async def test_schema_probe_compares_all_heads_without_mutating_schema(revisions):
    from sqlalchemy.ext.asyncio import create_async_engine

    from tests.pg_races import assert_migrated

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.execute(text("CREATE TABLE alembic_version (version_num TEXT)"))
            for revision in revisions:
                await connection.execute(
                    text("INSERT INTO alembic_version VALUES (:revision)"), {"revision": revision}
                )
        with pytest.raises(ValueError, match="all worktree heads"):
            await assert_migrated(engine, heads={"a", "b"})
        async with engine.connect() as connection:
            assert set(
                (
                    await connection.execute(text("SELECT version_num FROM alembic_version"))
                ).scalars()
            ) == set(revisions)
        await assert_migrated(engine, heads=set(revisions))
    finally:
        await engine.dispose()


def test_strict_lane_counts_groups_after_deselection(tmp_path):
    result = strict_run(tmp_path, GOOD_GROUPS, selection="pg_race")
    assert result.returncode != 0


@pytest.mark.asyncio
async def test_worker_ready_handshake_precedes_any_store_work():
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    env.pop("DM_TEST_DATABASE_URL", None)
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-u",
        "-c",
        WORKER,
        str(uuid.uuid4()),
        cwd=ROOT,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        assert await asyncio.wait_for(process.stdout.readline(), 60) == b"ready\n"
        assert process.returncode is None
    finally:
        if process.returncode is None:
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), 60)
        except (TimeoutError, asyncio.CancelledError):
            if process.returncode is None:
                process.kill()
            await process.wait()
            raise


def strict_repository_run(*, deselect=None, plugin=None, require_runtime=True):
    return subprocess.run(  # noqa: S603 -- fixed repository pytest command and exact deselection
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            *(["-p", plugin.stem] if plugin else []),
            "-W",
            "ignore",
            "-m",
            "pg_race or foundation_redis or security_foundation or parser_runtime",
            "--require-security-foundation",
            *(["--require-parser-runtime"] if require_runtime else []),
            *(["--deselect=" + deselect] if deselect else []),
        ],
        cwd=ROOT,
        env={
            **os.environ,
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": os.pathsep.join(
                [
                    str(ROOT),
                    *([str(plugin.parent)] if plugin else []),
                    os.environ.get("PYTHONPATH", ""),
                ]
            ),
        },
        capture_output=True,
        text=True,
        # A full strict selection of the whole repository: the hosted lane sets the budget.
        timeout=float(os.environ.get("DM_STRICT_NESTED_TIMEOUT_SECONDS", "1200")),
        check=False,
    )


def test_full_strict_command_requires_parser_daemon(tmp_path):
    plugin = tmp_path / "missing_parser_daemon.py"
    plugin.write_text(
        "from types import SimpleNamespace\n"
        "from subprocess import TimeoutExpired\n"
        "from tests import parser_runtime_support as runtime\n"
        "runtime.Path = lambda path: SimpleNamespace(is_file=lambda: True)\n"
        "def missing_daemon(*args, **kwargs): raise FileNotFoundError\n"
        "runtime.subprocess = SimpleNamespace(run=missing_daemon, TimeoutExpired=TimeoutExpired)\n"
    )
    result = strict_repository_run(plugin=plugin)
    assert result.returncode == 4, result.stdout + result.stderr
    assert result.stderr.strip() == "ERROR: requires local dedicated Docker daemon"
    assert not result.stdout


def test_full_strict_command_requires_broker_evidence(tmp_path):
    if not os.environ.get("DM_TEST_DATABASE_URL") or not os.environ.get("DM_TEST_REDIS_URL"):
        pytest.skip("requires explicit disposable migrated PostgreSQL and Redis")
    report_path = tmp_path / "runtime_reports.json"
    plugin = tmp_path / "broker_evidence_preflight.py"
    from tests.parser_runtime_support import prerequisite

    # This negative checks broker evidence even on a store-only host. Actual
    # runtime acceptance still requires --require-parser-runtime and zero skips.
    require_runtime = prerequisite() is None
    plugin.write_text(
        "import json\nfrom pathlib import Path\n"
        "from tests import parser_runtime_support as runtime\n"
        "reason = runtime.prerequisite()\n"
        "runtime_nodes, nonpasses = [], []\n"
        "def pytest_collection_finish(session):\n"
        "    runtime_nodes.extend(item.nodeid for item in session.items if item.get_closest_marker('parser_runtime'))\n"
        "def pytest_runtest_logreport(report):\n"
        "    if not report.passed or hasattr(report, 'wasxfail'):\n"
        "        crash = getattr(report.longrepr, 'reprcrash', None)\n"
        "        message = report.longrepr[2] if report.skipped else crash.message if crash else str(report.longrepr)\n"
        "        nonpasses.append([report.nodeid, report.when, report.outcome, message])\n"
        "def pytest_sessionfinish(session, exitstatus):\n"
        f"    Path({str(report_path)!r}).write_text(json.dumps([reason, runtime_nodes, nonpasses]))\n"
    )
    node = "tests/test_parser_runner.py::test_broker_reservation_admission_evidence"
    result = strict_repository_run(deselect=node, plugin=plugin, require_runtime=require_runtime)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "parser-runner: missing_admission_observation" in output
    assert "POST /parser/v1/reservations" in output and node in output
    assert "FAILED " not in output
    assert "ERROR " not in output
    assert "pg_race=" in output and "foundation_redis=" in output
    reason, runtime_nodes, nonpasses = json.loads(report_path.read_text())
    assert runtime_nodes
    if reason:
        assert not require_runtime, output
        assert {report[0] for report in nonpasses} == set(runtime_nodes), output
        assert all(
            report[1:] == ["setup", "skipped", "Skipped: " + reason] for report in nonpasses
        ), output
    else:
        assert require_runtime and "parser_runtime=" in output, output
        assert not nonpasses, output


@pytest.mark.parametrize("runtime_absent", [False, True])
def test_strict_lane_validates_broker_inventory_when_api_is_complete(tmp_path, runtime_absent):
    extra = """
from parser_runner.main import create_app
from scripts.parser_runner_policy import policy_inputs
from tests.parser_runner_helpers import InventoryRefusalRuntime
from scripts.generate_route_policy import inventory_app
def both_inputs():
    policies, budgets = policy_inputs()
    return (foundation.PolicyInputs('api', (), {}, {}, {}, {}), foundation.PolicyInputs('parser-runner', inventory_app(create_app(runtime=InventoryRefusalRuntime())), policies, budgets, {}, {}))
foundation._policy_inputs = both_inputs
"""
    body = GOOD_GROUPS
    if runtime_absent:
        extra += """
from tests import parser_runtime_support as runtime
from tests.parser_runner_helpers import parser_runtime
runtime.prerequisite = lambda: 'requires local dedicated Docker daemon'
def pytest_addoption(parser):
    foundation.pytest_addoption(parser)
    runtime.addoption(parser)
"""
        body += """
@pytest.mark.parser_runtime
def test_runtime(parser_runtime):
    raise AssertionError('unavailable runtime must skip before executing')
"""
    result = strict_run(tmp_path, body, extra=extra)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "parser-runner: missing_admission_observation" in output
    assert "POST /parser/v1/reservations" in output
    assert "test_broker_reservation_admission_evidence" in output
    if runtime_absent:
        assert "1 skipped" in output
        assert "ERROR " not in output and "FAILED " not in output


def test_strict_lane_fails_closed_if_second_inventory_cannot_load(tmp_path):
    result = strict_run(
        tmp_path,
        GOOD_GROUPS,
        extra="""
def broken():
    yield foundation.PolicyInputs('api', (), {}, {}, {}, {})
    raise ValueError('synthetic untrusted value must never print')
foundation._policy_inputs = broken
""",
    )
    assert result.returncode == 1
    assert "policy_inventory_load_failure" in result.stdout
    assert "synthetic untrusted" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "postgresql+asyncpg://other:secret@host/disposable",
        "postgresql+psycopg://host/disposable",
    ],
)
def test_migration_database_must_be_explicit_and_separate(monkeypatch, url):
    from tests.pg_races import validate_migration_url

    monkeypatch.setenv("DM_TEST_DATABASE_URL", "postgresql+asyncpg://host/disposable")
    with pytest.raises(ValueError) as error:
        validate_migration_url(url)
    assert "secret" not in str(error.value)


def test_strict_requires_migration_node_calls(tmp_path):
    result = strict_run(
        tmp_path,
        GOOD_GROUPS,
        extra="foundation.REQUIRED_MIGRATION_NODES = frozenset({'test_synthetic.py::test_missing_migration'})\n",
    )
    assert result.returncode != 0
    assert "migration" in result.stdout + result.stderr


def test_strict_requires_replay_node_calls(tmp_path):
    """An absent/renamed/deselected restore-replay node fails strict finish."""
    result = strict_run(
        tmp_path,
        GOOD_GROUPS,
        extra="foundation.REQUIRED_REPLAY_NODES = frozenset({'test_synthetic.py::test_missing_replay'})\n",
    )
    assert result.returncode != 0


@pytest.mark.parametrize("body", ["pytest.skip('missing')", "pytest.xfail('missing')", "pass"])
def test_strict_replay_requires_passing_call(tmp_path, body):
    result = strict_run(
        tmp_path,
        GOOD_GROUPS + "@pytest.mark.security_foundation\ndef test_replay(): " + body + "\n",
        extra="foundation.REQUIRED_REPLAY_NODES = frozenset({'test_synthetic.py::test_replay'})\n",
    )
    assert (result.returncode == 0) == (body == "pass"), result.stdout + result.stderr


def test_strict_migration_probe_failure_is_sanitized(tmp_path):
    result = strict_run(
        tmp_path,
        GOOD_GROUPS,
        extra="async def failed_migration(url): raise RuntimeError('hidden-dsn')\nfoundation.probe_migration_store = failed_migration\n",
    )
    assert result.returncode != 0
    assert "hidden-dsn" not in result.stdout + result.stderr


@pytest.mark.parametrize("body", ["pytest.skip('missing')", "pytest.xfail('missing')", "pass"])
def test_strict_migration_requires_passing_call(tmp_path, body):
    result = strict_run(
        tmp_path,
        GOOD_GROUPS + "@pytest.mark.security_foundation\ndef test_migration(): " + body + "\n",
        extra="foundation.REQUIRED_MIGRATION_NODES = frozenset({'test_synthetic.py::test_migration'})\n",
    )
    assert (result.returncode == 0) == (body == "pass"), result.stdout + result.stderr


@pytest.mark.asyncio
async def test_migration_probe_rejects_server_alias_of_the_application_database(monkeypatch):
    from contextlib import asynccontextmanager

    from sqlalchemy.engine import make_url

    from tests import pg_races as foundation

    class Engine:
        @asynccontextmanager
        async def connect(self):
            yield self

        async def scalar(self, statement):
            return "app"

        async def execute(self, statement):
            return self

        def one(self):
            return ("app", "same-cluster")

        async def dispose(self):
            pass

    monkeypatch.setenv("DM_TEST_DATABASE_URL", "postgresql+asyncpg://localhost/app")
    monkeypatch.delenv("DM_DATABASE_URL", raising=False)
    monkeypatch.setattr(foundation, "create_async_engine", lambda url: Engine())
    with pytest.raises(ValueError, match="separate"):
        await foundation.probe_migration_store(make_url("postgresql+asyncpg://127.0.0.1/app"))


def test_strict_lane_requires_file_egress_evidence(tmp_path):
    """A real deselection leaves the exact required file node without a passing call report."""
    node = "test_synthetic.py::test_original_bytes"
    result = strict_run(
        tmp_path,
        # GOOD_GROUPS carries strict_run's required migration node, so only the file node is missing.
        GOOD_GROUPS + "@pytest.mark.security_foundation\ndef test_original_bytes(): pass\n",
        extra=f"foundation._required_file_regressions = lambda: ({node!r},)\n",
        selection="pg_race or foundation_redis",
    )
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "missing-regression-evidence" in output and node in output


def test_required_nodes_name_existing_files():
    """Every node the harness requires has a file, with the extension and on the core alone."""
    from tests import pg_races

    for node in pg_races._required_nodes():
        assert (ROOT / node.split("::")[0]).is_file(), node
    for node in core_required_nodes():
        assert (ROOT / node.split("::")[0]).is_file(), node


def core_required_nodes() -> list[str]:
    """The nodes the strict lane requires on the core alone (a fresh interpreter, no extension)."""
    listed = subprocess.run(  # noqa: S603 -- fixed interpreter and literal source
        [
            sys.executable,
            "-c",
            "from tests import pg_races; "
            "print(*sorted(pg_races._required_nodes() | pg_races.SECOPS_PG_NODES), sep='\\n')",
        ],
        cwd=ROOT,
        env={**os.environ, "DM_EXTENSIONS": ""},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    assert listed
    return listed


@pytest.mark.parametrize("extensions", ["", HOSTED_EXTENSION])
def test_strict_lane_accepts_a_hosted_skip_only_on_the_core_alone(tmp_path, extensions):
    body = (
        GOOD_GROUPS
        + """
from tests.edition import HOSTED_ONLY, requires_hosted
@requires_hosted
@pytest.mark.security_foundation
def test_hosted_case(): pytest.skip(HOSTED_ONLY)  # refused wherever the case runs
"""
    )
    result = strict_run(tmp_path, body, env_change={"DM_EXTENSIONS": extensions})
    output = result.stdout + result.stderr
    assert (result.returncode == 0) is (extensions == ""), output
