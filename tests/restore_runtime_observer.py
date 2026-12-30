"""External /proc + cgroup observer. Missing measurements fail, never invent zeros."""

import asyncio
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from app.backup.archive import BACKUP_TABLES
from app.models.family import Family
from app.models.family_key import FamilyKey


async def destination_snapshot():
    url = os.environ.get("DM_TEST_DATABASE_URL", "")
    if not url.startswith("postgresql+asyncpg://"):
        raise RuntimeError("explicit disposable migrated PostgreSQL required")
    engine = create_async_engine(url)
    digest = hashlib.sha256()
    try:
        async with engine.connect() as connection:
            for model in [Family, FamilyKey, *(t[0] for t in BACKUP_TABLES)]:
                table = model.__table__
                # Hash real destination rows including ciphertext, never publish them.
                rows = await connection.stream(select(table).order_by(table.c.id))
                async for row in rows:
                    digest.update(repr(tuple(row)).encode())
        root = Path(os.environ["DM_BLOB_FS_ROOT"])
        for path in sorted(root.rglob("*")):
            if path.is_file():
                digest.update(str(path.relative_to(root)).encode())
                with path.open("rb") as file:
                    while chunk := file.read(65536):
                        digest.update(chunk)
        return digest.hexdigest()
    finally:
        await engine.dispose()


def process_sample(pid):
    status = dict(
        line.split(":", 1) for line in Path(f"/proc/{pid}/status").read_text().splitlines()
    )
    rss = int(status["VmRSS"].split()[0]) * 1024
    raw = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    cpu = (int(raw[11]) + int(raw[12])) / os.sysconf("SC_CLK_TCK")
    return rss, cpu


# st_blocks also counts a file's extent-tree index blocks: a 10 GiB fallocate needs ~80 extents, more
# than an ext4 inode holds, so a hosted runner measured reserved + 4096. This bounds that
# filesystem metadata only; the reservation itself stays checked against 10 GiB exactly.
SPOOL_METADATA_SLACK_BYTES = 16 * 4096


async def measure_adversarial_restore(case, *, entrypoint):
    if not os.environ.get("DM_TEST_RESTORE_RUNNER_IMAGE"):
        raise RuntimeError("staged immutable DM_TEST_RESTORE_RUNNER_IMAGE required")
    before = await destination_snapshot()
    with tempfile.TemporaryDirectory(prefix="restore-proof-") as directory:
        directory = Path(directory)
        source_path = directory / "source"
        # Fixture generation is outside the measured process and time interval.
        source_hash = hashlib.sha256()
        with case.source_factory() as source, source_path.open("wb") as output:
            while raw := source.read(65536):
                output.write(raw)
                source_hash.update(raw)
        spool = directory / "spool"
        spool.mkdir(mode=0o700)
        observation = directory / "observation.json"
        env = dict(
            os.environ,
            DM_RESTORE_SPOOL_DIR=str(spool),
            DM_RESTORE_RUNNER_IMAGE=os.environ["DM_TEST_RESTORE_RUNNER_IMAGE"],
            DM_DATABASE_URL=os.environ["DM_TEST_DATABASE_URL"],
        )
        started = time.monotonic()
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "tests.restore_runtime_entry",
            entrypoint,
            str(source_path),
            str(observation),
            env=env,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        observer_argv = [
            sys.executable,
            "-I",
            str(Path(__file__).with_name("restore_privileged_observer.py")),
            str(process.pid),
            str(spool),
            str(observation),
        ]
        if os.geteuid() != 0:
            observer_argv = ["/usr/bin/sudo", "-n", "--", *observer_argv]
        monitor = await asyncio.create_subprocess_exec(
            *observer_argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
        try:
            async with asyncio.timeout(1805):
                stderr = await process.stderr.read(4097)
                if len(stderr) > 4096:
                    raise AssertionError("unbounded restore stderr")
                exit_code = await process.wait()
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
            async with asyncio.timeout(5):
                observed_bytes = await monitor.stdout.read(8193)
                assert len(observed_bytes) <= 8192
                assert await monitor.wait() == 0, "privileged read-only observer unavailable"
            observed = json.loads(observed_bytes)
        elapsed = time.monotonic() - started
        telemetry = json.loads(observation.read_text())
        # Require externally sampled cgroups, even on refusal/crash. Metadata-only
        # failures still launch the real worker, so there must be a visible group.
        peak, cpu = observed["parent_peak_rss_bytes"], observed["parent_cpu_seconds"]
        reserved = observed["spool_reserved_peak_bytes"]
        allocated = observed["spool_allocated_peak_bytes"]
        written = observed["spool_written_peak_bytes"]
        child_tmp, tree_rss = (
            observed["child_tmp_peak_bytes"],
            observed["runner_tree_peak_rss_bytes"],
        )
        actual = observed
        if not observed["cgroup_seen"] or not peak or not reserved:
            missing = [
                name
                for name, value in (
                    ("cgroup_seen", observed["cgroup_seen"]),
                    ("parent_peak_rss_bytes", peak),
                    ("spool_reserved_peak_bytes", reserved),
                )
                if not value
            ]
            # Codes and source lines only (tests/restore_runtime_entry.py), never stderr text.
            raise AssertionError(
                f"missing actual restore resource observations {missing}; exit {exit_code};"
                f" refusal {telemetry.get('refusal_code')};"
                f" cgroup published {'cgroup_path' in telemetry};"
                f" failure {telemetry.get('failure_chain')}"
            )
        after = await destination_snapshot()
        proof = {
            "case": case.name,
            "input_sha256": source_hash.hexdigest(),
            "input_bytes": source_path.stat().st_size,
            "parent_manifest_output_bytes": telemetry.get("parent_manifest_output_bytes"),
            "parent_aggregate_output_bytes": telemetry.get("parent_aggregate_output_bytes"),
            "completed_blob_members": telemetry.get("completed_blob_members"),
            "entrypoint": entrypoint,
            "image": env["DM_RESTORE_RUNNER_IMAGE"],
            "parent_peak_rss_bytes": peak,
            "parent_cpu_seconds": cpu,
            "runner_tree_peak_memory_bytes": max(actual["memory_peak"], telemetry["memory_peak"]),
            "runner_tree_peak_rss_bytes": tree_rss,
            "runner_tree_cpu_seconds": max(actual["cpu_usage_usec"], telemetry["cpu_usage_usec"])
            / 1000000,
            "combined_wall_seconds": elapsed,
            "child_tmp_peak_bytes": child_tmp,
            "spool_reserved_peak_bytes": reserved,
            "spool_allocated_peak_bytes": allocated,
            "spool_written_peak_bytes": written,
            "destination_before": before,
            "destination_after": after,
            "exit_code": exit_code,
            "stderr": stderr.decode(),
            "remaining_spools": len(list(spool.glob("restore-*"))),
            **{name: telemetry[name] for name in ["unwrap_calls", "kdf_calls", "kms_wrap_calls"]},
        }
        proof["refusal_code"] = telemetry.get("refusal_code", "success")
        # Codes and source lines only (tests/restore_runtime_entry.py), never message text.
        proof["failure_chain"] = telemetry.get("failure_chain")
        proof["combined_cpu_seconds"] = cpu + proof["runner_tree_cpu_seconds"]
        # Cleanup is verified against the actual cgroup populated bit, not a flag.
        group = Path(telemetry["cgroup_path"])
        proof["live_children"] = int(
            group.exists()
            and dict(
                line.split() for line in (group / "cgroup.events").read_text().splitlines()
            ).get("populated")
            != "0"
        )
        artifact = Path(os.environ["DM_TEST_RESTORE_EVIDENCE_DIR"])
        artifact.mkdir(parents=True, exist_ok=True)
        (artifact / f"{case.name}-{entrypoint}.json").write_text(json.dumps(proof, indent=2))
        return proof
