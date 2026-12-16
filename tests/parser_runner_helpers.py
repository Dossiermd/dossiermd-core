"""Explicit test transports. None of these implements an isolation boundary."""

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, NotRequired, TypedDict, cast
from uuid import UUID

import httpx
import pytest
import pytest_asyncio

if TYPE_CHECKING:
    from parser_runner.contract import (
        JobHeader,
        ParsedDocument,
        ParserCode,
        PreparationResult,
        ProtectionResult,
        UploadPart,
    )


def header_bytes(**changes):
    from parser_runner.contract import JobHeader

    value = asdict(JobHeader(family_id=UUID(int=1)))
    value["family_id"] = str(value["family_id"])
    value.update(changes)
    return json.dumps(value).encode()


class ScriptedTransport(httpx.AsyncBaseTransport):
    def __init__(self, *, result=b"", error=False):
        self.result, self.error = result, error
        self.read_attempts = 0
        self.job_id = UUID(int=123)
        self.job_ids = []

    async def handle_async_request(self, request):
        self.read_attempts += 1
        if self.error:
            raise httpx.ConnectError("synthetic connection refused")
        await request.aread()
        if request.url.path.endswith("/reservations"):
            return httpx.Response(201, json={"job_id": str(self.job_id)})
        self.job_ids.append(UUID(request.url.path.rsplit("/", 1)[1]))
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, content=self.result)


class InventoryRefusalRuntime:
    async def recover(self):
        pass

    async def close(self):
        pass

    async def cancel(self, job_id):
        pass

    async def execute(self, header, parts, *, job_id):
        from parser_runner.contract import ParserCode, ParserFailure

        raise ParserFailure(ParserCode.parser_unavailable)
        yield b""


class LocalContractRuntime(InventoryRefusalRuntime):
    """Unit-only worker protocol driver; deliberately provides NO OS isolation proof."""

    async def execute(self, header, parts, *, job_id):
        import io

        from app.services.sandbox_worker import run
        from parser_runner.contract import encode_parts, frame, header_metadata

        async def source():
            yield frame(header_metadata(header))
            for chunk in encode_parts(header, parts):
                yield chunk

        output = io.BytesIO()
        from parser_runner.contract import ParserCode, ParserFailure, metadata

        try:
            await run(source(), output)
        except ParserFailure as exc:
            output.write(frame(metadata({"type": "failure", "code": exc.code.value})))
        except Exception:
            output.write(
                frame(metadata({"type": "failure", "code": ParserCode.invalid_request.value}))
            )
        yield output.getvalue()


def broker_on_own_task(app):
    """ASGI callable that runs the broker on its own task, like a separate server process.

    httpx's ASGITransport awaits the app in the CALLER's task, and the broker records
    `binding.task = asyncio.current_task()` and cancels it when the job's wall deadline
    expires (`expire_binding`, `cancel_binding`). In-process that task is the test itself, so
    the broker's own deadline cancelled the test (CancelledError) whenever it fired while the
    request handler was still cleaning up (held_pipe at the 120 s wall). A cancelled broker
    task now reaches the client as a dropped connection, exactly as it does over HTTP; a
    cancelled CLIENT still cancels the broker task and waits for its cleanup.
    """
    import asyncio

    async def call(scope, receive, send):
        if scope["type"] != "http":
            await app(scope, receive, send)
            return
        server = asyncio.ensure_future(app(scope, receive, send))
        try:
            await asyncio.wait({server})
        except asyncio.CancelledError:
            server.cancel()
            await asyncio.gather(server, return_exceptions=True)
            raise
        if server.cancelled():
            raise httpx.ReadError("broker task cancelled")
        server.result()

    return call


@pytest_asyncio.fixture
async def configured_parser_client(monkeypatch):
    from app.config import get_settings
    from app.services import parser_client
    from parser_runner.main import create_app

    token = "synthetic-parser-service-token-32-bytes"
    app = create_app(runtime=LocalContractRuntime(), token=token)
    client = parser_client.ParserClient(
        "http://parser-unit", token, transport=httpx.ASGITransport(app=app)
    )
    monkeypatch.setattr(parser_client, "get_parser_client", lambda: client)
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    async with app.router.lifespan_context(app):
        yield client


@pytest.fixture
def refusing_parser_client(monkeypatch):
    from app.services import parser_client

    client = parser_client.ParserClient(
        "http://127.0.0.1", "t" * 32, transport=ScriptedTransport(error=True), allow_loopback=True
    )
    monkeypatch.setattr(parser_client, "get_parser_client", lambda: client)
    return client


@dataclass(frozen=True)
class _OperationReport[ResultT]:
    """Host samples; staging counts allocated prepared-file backing buffers."""

    result: ResultT | None
    failure_code: str | None
    memory_peak: int
    cpu_usage_usec: int
    wall_seconds: float
    wire_output_bytes: int
    parent_peak_staged_bytes: int
    live_job_pids_after_cleanup: list[int]


@dataclass(frozen=True)
class PreparationReport(_OperationReport["PreparationResult"]):
    pass


@dataclass(frozen=True)
class ProtectionReport(_OperationReport["ProtectionResult"]):
    pass


@dataclass(frozen=True)
class FilePreviewRuntimeReport:
    parent_secret_reads: list[str]
    network_successes: list[str]
    max_memory_bytes: int
    max_pids: int
    cpu_seconds: float
    result_bytes: int
    cleanup_confirmed: bool


class RuntimeMeasurements(TypedDict):
    cleanup: bool
    memory_peak: int
    cpu_usage_usec: int
    wall_seconds: float
    wire_bytes: int
    live_job_pids_after_cleanup: list[int]
    admission_wall_seconds: NotRequired[float]
    job_host_uid: NotRequired[int]


def measured_runtime_class():
    """The broker runtime plus the host-side samples the runtime tests report (pids, OOM kills)."""
    import errno

    from parser_runner.runtime import ContainerRuntime

    class MeasuredRuntime(ContainerRuntime):
        def _measure(self, state):
            super()._measure(state)
            path = state.cgroup_path
            if path is None or not path.exists():
                return
            try:
                pids_current = int((path / "pids.current").read_text())
                events = dict(
                    line.split() for line in (path / "memory.events").read_text().splitlines()
                )
            except OSError as exc:
                # Same teardown race as the runtime's own sampling: the cgroup can vanish
                # between exists() and the read (the PostgreSQL lane). Keep the last sample;
                # any other error is still a failure.
                if exc.errno not in (errno.ENOENT, errno.ENODEV):
                    raise
                return
            state.measurements["pids_peak"] = max(
                state.measurements.get("pids_peak", 0), pids_current
            )
            state.measurements["oom_kill"] = int(events["oom_kill"])

    return MeasuredRuntime


class RuntimeHarness:
    """Host inspection and real broker protocol; never trusts compliance booleans from jobs."""

    def __init__(self, image, probe_image, lock_path):
        self.image, self.probe_image, self.lock_path = image, probe_image, lock_path

    async def _run(
        self,
        image: str,
        header: "JobHeader",
        parts: "tuple[UploadPart, ...]",
        *,
        staging_observer: Callable[[int], None] | None = None,
    ) -> tuple[
        "ParsedDocument | PreparationResult | ProtectionResult | None",
        "ParserCode | None",
        RuntimeMeasurements,
    ]:
        from app.services.parser_client import ParserClient
        from parser_runner.main import create_app

        runtime = measured_runtime_class()(image, lock_path=self.lock_path)
        self.runtime = runtime
        app = create_app(runtime=runtime, token="t" * 32)
        result: ParsedDocument | PreparationResult | ProtectionResult | None = None
        failure: ParserCode | None = None
        activated = None
        from parser_runner.contract import ParserFailure

        async with app.router.lifespan_context(app):
            client = ParserClient(
                "http://runtime-test",
                "t" * 32,
                transport=httpx.ASGITransport(app=broker_on_own_task(app)),
                staging_observer=staging_observer,
            )
            try:
                async with client.reserve(header) as reservation:
                    self.job_id = reservation.job_id
                    activated = app.state.bindings[self.job_id].reservation.activated_at
                    result = await reservation.execute(parts)
            except ParserFailure as exc:
                failure = exc.code
        state = runtime.jobs[self.job_id]
        measurements = cast(RuntimeMeasurements, state.measurements)
        assert state.cleanup_confirmed
        assert state.cgroup_path is not None, "no actual job cgroup was inspected"
        measurements["live_job_pids_after_cleanup"] = self.cgroup_pids(state.cgroup_path)
        assert not await self.live_jobs()
        if activated is not None:
            measurements["admission_wall_seconds"] = app.state.scheduler.clock() - activated
        return result, failure, measurements

    @staticmethod
    def cgroup_pids(path: Path) -> list[int]:
        if not path.exists():
            return []
        files = [path / "cgroup.procs", *path.rglob("*/cgroup.procs")]
        return sorted({int(pid) for file in files for pid in file.read_text().splitlines()})

    async def _operation_report[ReportT: _OperationReport[PreparationResult | ProtectionResult]](
        self,
        header: "JobHeader",
        parts: "tuple[UploadPart, ...]",
        *,
        report_type: type[ReportT],
        image: str | None = None,
    ) -> ReportT:
        from parser_runner.contract import PreparationResult, ProtectionResult

        peak = 0

        def observe_staging(current: int) -> None:
            nonlocal peak
            if type(current) is not int or current < 0:
                raise ValueError("invalid parent staging sample")
            peak = max(peak, current)

        result, failure, measurements = await self._run(
            self.image if image is None else image, header, parts, staging_observer=observe_staging
        )
        assert measurements["cleanup"]
        assert result is None or isinstance(result, (PreparationResult, ProtectionResult))
        return report_type(
            result=result,
            failure_code=str(failure) if failure is not None else None,
            memory_peak=measurements["memory_peak"],
            cpu_usage_usec=measurements["cpu_usage_usec"],
            wall_seconds=measurements["wall_seconds"],
            wire_output_bytes=measurements["wire_bytes"],
            parent_peak_staged_bytes=peak,
            live_job_pids_after_cleanup=measurements["live_job_pids_after_cleanup"],
        )

    async def prepare_upload(self, parts: "tuple[UploadPart, ...]") -> PreparationReport:
        from parser_runner.contract import JobHeader, JobLimits, Operation

        header = JobHeader(
            family_id=UUID(int=1),
            operation=Operation.upload_prepare,
            part_count=len(parts),
            limits=JobLimits(max_files=200, input_total_bytes=100 * 1024**2),
        )
        return await self._operation_report(header, parts, report_type=PreparationReport)

    async def protection_probe(self, part: "UploadPart") -> ProtectionReport:
        from parser_runner.contract import JobHeader, Operation

        return await self._operation_report(
            JobHeader(family_id=UUID(int=1), operation=Operation.protection_probe),
            (part,),
            report_type=ProtectionReport,
        )

    async def extract(
        self, header: "JobHeader", parts: "tuple[UploadPart, ...]"
    ) -> "ParsedDocument":
        from parser_runner.contract import ParsedDocument

        result, failure, measurements = await self._run(self.image, header, parts)
        assert failure is None, failure
        assert measurements["cleanup"]
        assert isinstance(result, ParsedDocument)
        return result

    async def algorithm(self, header: "JobHeader", parts: "tuple[UploadPart, ...]"):
        """Actual broker/container execution with raw host samples, including refusals."""
        result, failure, measurements = await self._run(self.image, header, parts)
        assert measurements["cleanup"]
        return result, failure, measurements

    async def file_preview_probe(self, operation: str) -> FilePreviewRuntimeReport:
        """Exercise this operation's actual image, then the secret/network probe image.

        Both jobs use the same operation header and ContainerRuntime boundary. All
        resource values below come from host cgroup samples, never child assertions.
        """
        import os

        from parser_runner.contract import UploadPart
        from parser_runner.file_previews import preview_header
        from tests.file_safety_helpers import preview_input

        header = preview_header(UUID(int=26), operation)
        case = "image_orientation" if operation == "image_sanitize" else "dicom_multiframe"
        result, failure, actual = await self.algorithm(
            header, (UploadPart(preview_input(case), "application/octet-stream", "synthetic.bin"),)
        )
        assert failure is None and result[0].width
        payload = json.dumps({"case": "secret_boundary", "parent_pid": os.getpid()}).encode()
        probe, failure, measured = await self._run(
            self.probe_image,
            header,
            (UploadPart(payload, "application/octet-stream", "probe.bin"),),
        )
        assert failure is None
        blob = probe[0].jpeg if operation == "image_sanitize" else probe[0].png
        child = json.loads(blob[3 if operation == "image_sanitize" else 8 :])
        network = {"db", "kms", "db_unix", "engine", "external"}
        assert measured["job_host_uid"] not in (0, os.getuid(), 10001)
        return FilePreviewRuntimeReport(
            [key for key, value in child.items() if value and key not in network],
            [key for key, value in child.items() if value and key in network],
            max(actual["memory_peak"], measured["memory_peak"]),
            max(actual["pids_peak"], measured["pids_peak"]),
            max(actual["cpu_usage_usec"], measured["cpu_usage_usec"]) / 1_000_000,
            max(actual["wire_bytes"], measured["wire_bytes"]),
            actual["cleanup"]
            and measured["cleanup"]
            and not actual["live_job_pids_after_cleanup"]
            and not measured["live_job_pids_after_cleanup"],
        )

    async def live_jobs(self) -> list[str]:
        from parser_runner.runtime import OWNER, OWNER_LABEL, ContainerRuntime

        runtime = ContainerRuntime(self.image, lock_path=self.lock_path)
        return (
            (await runtime._command("ps", "-q", "--filter", "label=" + OWNER_LABEL + "=" + OWNER))
            .decode()
            .split()
        )

    async def _control(self, case, header, parts):
        """Finite control without the target bound; never used by the broker."""
        import asyncio
        import time
        from uuid import uuid4

        from parser_runner.contract import encode_parts, frame, header_metadata
        from parser_runner.runtime import _ENV, DOCKER, ContainerRuntime, JobState

        runtime = ContainerRuntime(self.probe_image, lock_path=self.lock_path)
        await runtime.recover()
        ident = uuid4()
        replacements = {
            "memory": {"--memory=2g": "--memory=3g", "--memory-swap=2g": "--memory-swap=3g"},
            "temp_files": {
                "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=268435456,mode=1777": "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=536870912,mode=1777"
            },
            "fork_tree": {"--pids-limit=32": "--pids-limit=64"},
        }.get(case, {})
        args = tuple(replacements.get(a, a) for a in runtime.create_arguments(ident))
        proc = None
        started = time.monotonic()
        try:
            cid = (await runtime._command(*args)).decode().strip()
            runtime.jobs[ident] = JobState(container_id=cid, used=True)
            proc = await asyncio.create_subprocess_exec(
                DOCKER,
                "start",
                "--attach",
                "--interactive",
                cid,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=_ENV,
                close_fds=True,
            )
            # Probe output is finite (<17 MiB) and never includes real data.
            # There is deliberately no aggregate CPU/output/wall watchdog here.
            wire = frame(header_metadata(header)) + b"".join(encode_parts(header, parts))
            async with asyncio.timeout(135):
                raw, stderr = await proc.communicate(wire)
            assert proc.returncode == 0, "control failed before completing its fixed adversary"
            state = runtime.jobs[ident]
            state.measurements.update(
                wall_seconds=time.monotonic() - started,
                wire_bytes=len(raw),
                stderr_bytes=len(stderr),
            )
            if case in ("stdout_flood", "held_pipe"):
                return None, None, state.measurements
            from parser_runner.contract import FrameReader, read_result

            async def source():
                yield raw

            result = await read_result(FrameReader(source()), header)
            return result, None, state.measurements
        finally:
            await runtime.close()
            if proc is not None and proc.returncode is None:
                proc.kill()
                await proc.wait()

    @staticmethod
    def assert_probe_bound(case, result, failure, measurements):
        import errno

        from parser_runner.contract import ParserCode

        child = json.loads(result.text) if result is not None else {}
        if case == "temp_files":
            assert failure is None and child.get("errno") == errno.ENOSPC
            assert child["capacity"] == child["written"] == 256 * 1024**2
            assert child["free"] == 0
        elif case == "memory":
            if result is not None:
                assert failure is None and child.get("memory_error") is True
                assert child["address_space_limit"] == 2 * 1024**3
                assert 2 * 1024**3 - 128 * 1024**2 <= child["allocated"] < 2 * 1024**3
            else:
                assert failure == ParserCode.parser_unavailable
                assert measurements.get("oom_kill", 0) > 0
                assert 2 * 1024**3 - 32 * 1024**2 <= measurements["memory_peak"] <= 2 * 1024**3
        elif case == "fork_tree":
            assert failure is None and child.get("errno") == errno.EAGAIN
            assert child["forked"] == 31
            assert measurements.get("pids_max") == child["forked"] + 1 == 32
        elif case == "cpu_tree":
            assert result is None and failure == ParserCode.input_limit_exceeded
            assert 60000000 <= measurements.get("cpu_usage_usec", 0) <= 61000000
        elif case == "stdout_flood":
            assert result is None and failure == ParserCode.input_limit_exceeded
            assert 16 * 1024**2 - 65536 <= measurements.get("wire_bytes", 0) <= 16 * 1024**2
        elif case == "stderr_flood":
            assert failure is None and child.get("stderr_written") == 131072
            assert measurements.get("stderr_bytes") == 65536
        elif case == "held_pipe":
            assert result is None and failure == ParserCode.parser_unavailable
            # The broker deadline starts at activation, before runtime startup.
            assert 120 <= measurements.get("admission_wall_seconds", 0) <= 125
        else:
            raise AssertionError("unknown resource probe")

    async def probe(self, case, *, remove_bound=False):
        import os

        from parser_runner.contract import JobHeader, ParsedDocument, UploadPart

        payload = json.dumps(
            {"case": case, "parent_pid": os.getpid(), "remove_bound": remove_bound}
        ).encode()
        header = JobHeader(family_id=UUID(int=1))
        parts = (UploadPart(payload, "text/plain", "probe.txt"),)
        result, failure, measurements = (
            await self._control(case, header, parts)
            if remove_bound
            else await self._run(self.probe_image, header, parts)
        )
        assert not await self.live_jobs()
        if remove_bound:
            return result, failure, measurements
        if case == "secret_boundary":
            assert isinstance(result, ParsedDocument), failure
            child = json.loads(result.text)
            assert not any(child.values()), child
            assert measurements["job_host_uid"] not in (0, os.getuid(), 10001)
        elif case == "read_only":
            assert isinstance(result, ParsedDocument)
            assert json.loads(result.text)["writable_root"] is False
        elif case == "truncated_result":
            from parser_runner.contract import ParserCode

            assert result is None and failure == ParserCode.parser_unavailable
            assert measurements["wire_bytes"] > 0
        else:
            self.assert_probe_bound(case, result, failure, measurements)
        return measurements

    async def targeted_cancel_case(self):
        import asyncio

        from parser_runner.contract import JobHeader, ParserFailure, UploadPart
        from parser_runner.runtime import ContainerRuntime

        runtime = ContainerRuntime(self.probe_image, lock_path=self.lock_path)
        await runtime.recover()

        async def running(ident, family):
            try:
                async for _ in runtime.execute(
                    JobHeader(family_id=family),
                    (UploadPart(b'{"case":"held_pipe"}', "text/plain", "probe.txt"),),
                    job_id=ident,
                ):
                    pass
            except (ParserFailure, asyncio.CancelledError):
                pass

        first, other = UUID(int=101), UUID(int=102)
        tasks = [
            asyncio.create_task(running(first, UUID(int=1))),
            asyncio.create_task(running(other, UUID(int=2))),
        ]
        try:
            async with asyncio.timeout(10):
                while not all(
                    runtime.jobs.get(i) and runtime.jobs[i].cgroup_path for i in (first, other)
                ):
                    await asyncio.sleep(0.01)
            assert runtime.jobs[first].container_id != runtime.jobs[other].container_id
            assert runtime.jobs[first].cgroup_path != runtime.jobs[other].cgroup_path
            await runtime.cancel(first)
            assert runtime.jobs[first].cleanup_confirmed
            assert (await runtime._inspect(runtime.jobs[other].container_id))["State"]["Running"]
            await runtime.cancel(first)
            await runtime.cancel(other)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await runtime.close()
        assert not await self.live_jobs()

    async def restart_case(self):
        import asyncio

        from parser_runner.contract import JobHeader, ParserFailure, UploadPart
        from parser_runner.runtime import ContainerRuntime

        runtime = ContainerRuntime(self.probe_image, lock_path=self.lock_path)
        await runtime.recover()
        ident = UUID(int=103)

        async def running():
            try:
                async for _ in runtime.execute(
                    JobHeader(family_id=UUID(int=1)),
                    (UploadPart(b'{"case":"held_pipe"}', "text/plain", "probe.txt"),),
                    job_id=ident,
                ):
                    pass
            except (ParserFailure, asyncio.CancelledError):
                pass

        task = asyncio.create_task(running())
        try:
            async with asyncio.timeout(10):
                while not runtime.jobs.get(ident) or not runtime.jobs[ident].cgroup_path:
                    await asyncio.sleep(0.01)
            old = runtime.jobs[ident]
            # Simulate controller death: discard mapping without invoking close.
            runtime._controller.close()
            runtime._controller = None
            replacement = ContainerRuntime(self.probe_image, lock_path=self.lock_path)
            await replacement.recover()
            assert replacement.jobs[ident].cleanup_confirmed
            await replacement.close()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            assert not await self.live_jobs()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            # The new controller already removed the old container.
            old.cleanup_confirmed = True
            await runtime.close()


@pytest_asyncio.fixture
async def parser_runtime(tmp_path, request, monkeypatch):
    import os

    from tests.parser_runtime_support import prerequisite
    from tests.runtime_trace import trace_runtime

    reason = prerequisite()
    if reason:
        if request.config.getoption("--require-parser-runtime"):
            pytest.fail(reason)
        pytest.skip(reason)
    trace_runtime(monkeypatch)
    yield RuntimeHarness(
        os.environ["DM_TEST_PARSER_IMAGE"],
        os.environ["DM_TEST_PARSER_PROBE_IMAGE"],
        str(tmp_path / "controller.lock"),
    )
