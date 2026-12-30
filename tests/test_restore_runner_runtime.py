"""Actual runtime acceptance; require explicitly on the provisioned owner host."""

import os

import pytest

from app.cli import _RESTORE_REFUSALS
from tests.restore_runtime_cases import ADVERSARIAL_RESTORE_CASES
from tests.restore_runtime_observer import (
    SPOOL_METADATA_SLACK_BYTES,
    measure_adversarial_restore,
)

pytestmark = [pytest.mark.security_foundation, pytest.mark.usefixtures("restore_runtime")]


@pytest.mark.parametrize("entrypoint", ["runner", "cli"])
@pytest.mark.parametrize("case", ADVERSARIAL_RESTORE_CASES, ids=lambda case: case.name)
async def test_hostile_restore_has_measured_resource_bounds_and_zero_effects(case, entrypoint):
    proof = await measure_adversarial_restore(case, entrypoint=entrypoint)
    assert proof["parent_peak_rss_bytes"] <= 2147483648
    assert proof["runner_tree_peak_memory_bytes"] <= 2147483648
    assert proof["runner_tree_cpu_seconds"] <= 900
    assert proof["combined_wall_seconds"] <= 1805
    assert proof["child_tmp_peak_bytes"] <= 268435456
    assert proof["spool_reserved_peak_bytes"] <= 10737418240
    assert (
        proof["spool_allocated_peak_bytes"]
        <= proof["spool_reserved_peak_bytes"] + SPOOL_METADATA_SLACK_BYTES
    )
    assert proof["spool_written_peak_bytes"] <= proof["spool_reserved_peak_bytes"]
    assert proof["unwrap_calls"] == proof["kdf_calls"] == proof["kms_wrap_calls"] == 0
    assert proof["destination_before"] == proof["destination_after"]
    assert proof["refusal_code"] == case.expected_code, proof["failure_chain"]
    assert proof["exit_code"] == 1
    refusal = "error: backup restore failed."  # what tests/restore_runtime_entry.py prints
    if entrypoint == "cli":
        refusal = _RESTORE_REFUSALS[case.expected_code]
    assert proof["stderr"] == f"{refusal}\n"
    assert proof["live_children"] == proof["remaining_spools"] == 0
    if case.name in {
        "late-forged-blob",
        "forged-deflate-over-256MiB",
        "aggregate-streamed-over-10GiB",
    }:
        assert proof["spool_written_peak_bytes"] > 1048576
    if case.name == "aggregate-streamed-over-10GiB":
        assert proof["spool_written_peak_bytes"] > 9 * 1024**3


async def test_actual_operator_runner_requires_immutable_staged_image():
    from app.backup.runner import OperatorRestoreRunner

    runner = OperatorRestoreRunner(image=os.environ.get("DM_TEST_RESTORE_RUNNER_IMAGE", ""))
    try:
        await runner.acquire()
        assert runner.runtime.ready
    finally:
        await runner.close()


async def test_actual_operator_runner_enforces_restore_profile(tmp_path):
    import asyncio
    import json
    import struct

    from app.backup.runner import OperatorRestoreRunner, RestoreProfile
    from parser_runner.runtime import _ENV, DOCKER
    from restore_runner.protocol import frame

    runner = OperatorRestoreRunner(
        image=os.environ.get("DM_TEST_RESTORE_RUNNER_IMAGE", ""), directory=tmp_path / "operator"
    )
    state = runner.runtime._job_state(runner.job_id)
    process = None
    try:
        await runner.acquire()
        # One operator lock remains held through preparation/apply/cleanup.
        second = OperatorRestoreRunner(
            image=runner.runtime.image, directory=tmp_path / "second-spool"
        )
        from app.backup.limits import BackupValidationError

        try:
            with pytest.raises(BackupValidationError):
                await second.acquire()
        finally:
            await second.close()
        state.used = True
        state.container_id = (
            (await runner.runtime._command(*runner.runtime.create_arguments(runner.job_id)))
            .decode()
            .strip()
        )
        process = state.process = await asyncio.create_subprocess_exec(
            DOCKER,
            "start",
            "--attach",
            "--interactive",
            state.container_id,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=_ENV,
            close_fds=True,
        )
        await runner.runtime._verify_started(state)
        process.stdin.write(
            frame(
                b"J",
                json.dumps(
                    {
                        "operation": "backup_restore_runtime_probe_v1",
                        "parent_pid": os.getpid(),
                        "fork": True,
                    }
                ).encode(),
            )
        )
        await process.stdin.drain()
        async with asyncio.timeout(5):
            length = struct.unpack("!I", await process.stdout.readexactly(4))[0]
            assert 1 <= length <= 1048576
            raw = await process.stdout.readexactly(length)
        assert raw[:1] == b"P"
        result = json.loads(raw[1:])
        for key in [
            "network_denied",
            "parent_secrets_unreadable",
            "host_mounts_absent",
            "read_only_root",
            "capabilities_empty",
            "no_new_privileges",
        ]:
            assert result[key], key
        assert result["pid"] == 1
        assert result["address_space_limit"] == 2147483648
        assert result["temporary_bytes"] == 268435456
        assert result["native_threads"] == "1"
        assert state.measurements["job_host_uid"] not in {0, os.getuid(), 10001}
        assert state.measurements["job_host_gid"] not in {0, os.getgid(), 10001}
        assert state.measurements["memory_max"] == 2147483648
        assert state.measurements["pids_max"] == 32
        assert RestoreProfile().wall_seconds == 1800 and RestoreProfile().cpu_seconds == 900
        group = state.cgroup_path
        await runner.close()
        assert not group.exists() or "populated 0" in (group / "cgroup.events").read_text()
        assert state.cleanup_confirmed and process.returncode is not None
    finally:
        await runner.close()


@pytest.fixture(autouse=True)
def runtime_paths(tmp_path, monkeypatch):
    root = tmp_path / "destination-blobs"
    root.mkdir()
    monkeypatch.setenv("DM_BLOB_FS_ROOT", str(root))
    monkeypatch.setenv(
        "DM_TEST_RESTORE_EVIDENCE_DIR",
        os.environ.get("DM_TEST_RESTORE_EVIDENCE_DIR", str(tmp_path / "evidence")),
    )
    monkeypatch.setenv("DM_RESTORE_SPOOL_DIR", str(tmp_path / "operator"))


async def test_operator_output_stream_exceeds_child_temporary_capacity():
    from tests.restore_runtime_cases import AdversarialRestoreCase, large_zip

    case = AdversarialRestoreCase(
        "valid-stream-over-256MiB", lambda: large_zip([134217728] * 3), "success"
    )
    proof = await measure_adversarial_restore(case, entrypoint="runner")
    assert proof["exit_code"] == 0
    assert proof["spool_written_peak_bytes"] > 268435456
    assert proof["parent_peak_rss_bytes"] <= 2147483648
    assert proof["runner_tree_peak_memory_bytes"] <= 2147483648
    assert proof["child_tmp_peak_bytes"] <= 268435456
    assert proof["runner_tree_cpu_seconds"] <= 900
    assert proof["combined_wall_seconds"] <= 1805
    assert proof["live_children"] == proof["remaining_spools"] == 0


@pytest.mark.parametrize("mode", ["memory", "temporary", "pids", "threads", "wall", "cpu"])
async def test_actual_runtime_overuse_and_timeout_kill_complete_job(tmp_path, mode):
    import asyncio
    import json
    import struct

    from app.backup.runner import OperatorRestoreRunner
    from parser_runner.contract import ParserFailure
    from parser_runner.runtime import _ENV, DOCKER
    from restore_runner.protocol import frame

    runner = OperatorRestoreRunner(
        image=os.environ.get("DM_TEST_RESTORE_RUNNER_IMAGE", ""), directory=tmp_path / "operator"
    )
    state = runner.runtime._job_state(runner.job_id)
    try:
        await runner.acquire()
        state.used = True
        state.container_id = (
            (await runner.runtime._command(*runner.runtime.create_arguments(runner.job_id)))
            .decode()
            .strip()
        )
        process = state.process = await asyncio.create_subprocess_exec(
            DOCKER,
            "start",
            "--attach",
            "--interactive",
            state.container_id,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=_ENV,
            close_fds=True,
        )
        await runner.runtime._verify_started(state)
        process.stdin.write(
            frame(
                b"J",
                json.dumps(
                    {
                        "operation": "backup_restore_runtime_probe_v1",
                        "parent_pid": os.getpid(),
                        "mode": mode,
                        "fork": mode in {"wall", "cpu"},
                    }
                ).encode(),
            )
        )
        await process.stdin.drain()

        async def read():
            size = struct.unpack("!I", await process.stdout.readexactly(4))[0]
            assert 1 <= size <= 1048576
            raw = await process.stdout.readexactly(size)
            return raw[:1], json.loads(raw[1:])

        async with asyncio.timeout(10):
            kind, _ = await read()
            assert kind == b"P"
            if mode in {"memory", "temporary", "pids", "threads"}:
                kind, result = await read()
                assert kind == b"T" and result["blocked"]
            elif mode == "wall":
                with pytest.raises(TimeoutError):
                    async with asyncio.timeout(0.1):
                        await process.wait()
            else:
                # Short test threshold drives the very same cgroup accounting
                # and kill implementation; production remains 300 s, margin 1 s.
                runner.runtime.cpu_limit_usec = 100000
                with pytest.raises(ParserFailure):
                    await runner.runtime._watch(state)
                assert state.measurements["cpu_usage_usec"] >= 100000
        group = state.cgroup_path
        await runner.close()
        assert state.cleanup_confirmed
        assert not group.exists() or "populated 0" in (group / "cgroup.events").read_text()
        assert state.measurements["memory_peak"] <= 2147483648
    finally:
        await runner.close()
