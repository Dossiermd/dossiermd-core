"""Real broker requests, deterministic runtime gates; no claim of OS isolation."""

import asyncio
from uuid import UUID

import httpx
import pytest

from tests.parser_runner_helpers import header_bytes

TOKEN = "t" * 32


def broker():
    from parser_runner.main import create_app
    from tests.parser_runner_helpers import InventoryRefusalRuntime

    return create_app(runtime=InventoryRefusalRuntime(), token=TOKEN)


async def test_authentication_precedes_body_read():
    app = broker()
    reads = []

    async def body():
        reads.append(True)
        yield b"untrusted"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://broker"
    ) as client:
        response = await client.post("/parser/v1/reservations", content=body())
    assert response.status_code == 401 and not reads


@pytest.mark.security_foundation
async def test_broker_reservation_admission_evidence():
    app = broker()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://broker",
            headers={"Authorization": "Bearer " + TOKEN},
        ) as client:
            first = await client.post("/parser/v1/reservations", content=header_bytes())
            assert first.status_code == 201
            refused = await client.post(
                "/parser/v1/reservations?wait=false", content=header_bytes()
            )
            assert refused.status_code == 503
            assert refused.json()["detail"]["code"] == "parser_busy"
            assert refused.headers["Retry-After"] == "1"
            await client.delete("/parser/v1/jobs/" + first.json()["job_id"])


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "operation",
    ["document_extract", "protection_probe", "upload_prepare", "image_sanitize", "dicom_preview"],
)
async def test_broker_execute_admission_evidence(operation):
    from app.services.parser_client import ParserClient
    from parser_runner.contract import (
        JobHeader,
        Operation,
        ParsedDocument,
        PreparationResult,
        ProtectionResult,
        UploadPart,
    )
    from parser_runner.main import create_app
    from tests.parser_runner_helpers import LocalContractRuntime

    app = create_app(runtime=LocalContractRuntime(), token=TOKEN)
    async with app.router.lifespan_context(app):
        client = ParserClient("http://broker", TOKEN, transport=httpx.ASGITransport(app=app))
        if operation in {"image_sanitize", "dicom_preview"}:
            from parser_runner.file_previews import preview_header
            from tests.file_safety_helpers import preview_input

            header = preview_header(UUID(int=26), operation)
            raw = preview_input(
                "image_orientation" if operation == "image_sanitize" else "dicom_multiframe"
            )
        else:
            header = JobHeader(family_id=UUID(int=1), operation=Operation(operation))
            raw = b"Exact report"
        async with client.reserve(header, wait=False) as r:
            result = await r.execute((UploadPart(raw, "text/plain", "source.txt"),))
        if operation == "document_extract":
            assert isinstance(result, ParsedDocument) and result.text == "Exact report"
        elif operation == "protection_probe":
            assert result == ProtectionResult(None, False)
        elif operation in {"image_sanitize", "dicom_preview"}:
            assert len(result) == 1 and result[0].width
        else:
            assert isinstance(result, PreparationResult) and result.files[0].data == b"Exact report"
            assert result.used_files == 1 and result.used_bytes == 12
        assert app.state.scheduler.snapshot().active == 0


@pytest.mark.security_foundation
async def test_broker_cancel_admission_evidence():
    app = broker()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://broker",
            headers={"Authorization": "Bearer " + TOKEN},
        ) as client:
            reserved = await client.post("/parser/v1/reservations", content=header_bytes())
            path = "/parser/v1/jobs/" + reserved.json()["job_id"]
            assert (await client.delete(path)).status_code == 204
            assert (await client.delete(path)).status_code == 204
            assert (await client.post(path, content=b"not read")).status_code == 503


async def test_scheduler_fairness_and_pending_bounds():
    from parser_runner.contract import ParserFailure
    from parser_runner.scheduler import Scheduler

    scheduler = Scheduler()
    a, b, c = (UUID(int=i) for i in (1, 2, 3))
    first = await scheduler.reserve(a)
    second = await scheduler.reserve(b)
    pending = [asyncio.create_task(scheduler.reserve(a)) for _ in range(10)]
    await asyncio.sleep(0)
    with pytest.raises(ParserFailure, match="parser_busy"):
        await scheduler.reserve(a)
    other = asyncio.create_task(scheduler.reserve(c))
    await asyncio.sleep(0)
    await first.close()
    assert (await pending[0]).active
    await pending[0].result().close()
    assert (await other).active
    assert scheduler.snapshot().active == 2
    for task in pending[1:]:
        task.cancel()
    await asyncio.gather(*pending[1:], return_exceptions=True)
    await other.result().close()
    await second.close()
    assert scheduler.snapshot().active == 0


async def test_execute_identity_and_cancel_creation_order():
    from parser_runner.contract import ParsedDocument, encode_result
    from parser_runner.main import create_app

    class Runtime:
        def __init__(self):
            self.ids, self.cancelled = [], []

        async def recover(self):
            pass

        async def close(self):
            pass

        async def cancel(self, job_id):
            self.cancelled.append(job_id)

        async def execute(self, header, parts, *, job_id):
            self.ids.append(job_id)
            for chunk in encode_result(ParsedDocument("exact")):
                yield chunk

    runtime = Runtime()
    app = create_app(runtime=runtime, token=TOKEN)
    from app.services.parser_client import ParserClient
    from parser_runner.contract import JobHeader, UploadPart

    async with app.router.lifespan_context(app):
        client = ParserClient("http://broker", TOKEN, transport=httpx.ASGITransport(app=app))
        async with client.reserve(JobHeader(family_id=UUID(int=1))) as r:
            ident = r.job_id
            result = await r.execute((UploadPart(b"x", "text/plain", "x.txt"),))
        assert result.text == "exact"
        assert runtime.ids == [ident] and ident in runtime.cancelled


async def test_broker_evidence_is_namespaced_and_pass_only(monkeypatch):
    from types import SimpleNamespace

    from tests.route_policy_evidence import AdmissionEvidence, regression_node

    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    node = "tests/test_parser_runner.py::test_broker_reservation_admission_evidence"
    token = regression_node.set(node)
    try:
        await test_broker_reservation_admission_evidence()
    finally:
        regression_node.reset(token)
    for phase in ("setup", "call", "teardown"):
        evidence.report(SimpleNamespace(nodeid=node, passed=True, when=phase))
    assert evidence.passed(service="parser-runner")[node]
    assert not evidence.passed(service="api").get(node)
    assert not evidence.violations


async def test_new_parser_service_has_no_legacy_cost_escape():
    from parser_runner.main import create_app
    from scripts.generate_route_policy import started_inventory
    from scripts.parser_runner_policy import policy_inputs
    from scripts.route_policy import validate_policies
    from tests.parser_runner_helpers import InventoryRefusalRuntime

    observed = await started_inventory(create_app(runtime=InventoryRefusalRuntime(), token=TOKEN))
    policies, budgets = policy_inputs()
    assert {"parser.family", "parser.pending", "parser.family_pending"} <= budgets.keys()
    assert len(observed) == len(policies) == 3
    assert all(
        p.realm == "service" and p.exposure == "private-service" and p.legacy_cost_debt is None
        for p in policies.values()
    )
    assert validate_policies(observed, policies, budgets=budgets, baseline={}, debt={}) == ()
    violations = validate_policies(
        observed, policies, budgets=budgets, baseline={}, debt={}, admission_evidence={}
    )
    assert "missing_admission_observation" in {v.code for v in violations}


@pytest.mark.security_foundation
async def test_broker_pending_admission_evidence():
    app = broker()
    from tests.parser_runner_helpers import header_bytes

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://broker",
            headers={"Authorization": "Bearer " + TOKEN},
        ) as client:
            active = [
                await client.post(
                    "/parser/v1/reservations", content=header_bytes(family_id=str(UUID(int=i)))
                )
                for i in (1, 2)
            ]
            pending = [
                asyncio.create_task(
                    client.post(
                        "/parser/v1/reservations", content=header_bytes(family_id=str(UUID(int=i)))
                    )
                )
                for i in ([3] * 10 + list(range(4, 94)))
            ]
            try:
                async with asyncio.timeout(3):
                    while app.state.scheduler.snapshot().pending < 100:
                        await asyncio.sleep(0)
                assert app.state.scheduler.snapshot().active == 2
                for family in (3, 94):
                    response = await client.post(
                        "/parser/v1/reservations",
                        content=header_bytes(family_id=str(UUID(int=family))),
                    )
                    assert response.status_code == 503
                    assert response.json()["detail"]["code"] == "parser_busy"
                assert app.state.scheduler.snapshot().pending == 100
            finally:
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for response in active:
                    await client.delete("/parser/v1/jobs/" + response.json()["job_id"])
            assert app.state.scheduler.snapshot().pending == 0
            assert app.state.scheduler.snapshot().active == 0


def _header():
    from parser_runner.contract import JobHeader, Operation

    return JobHeader(family_id=UUID(int=1), operation=Operation.document_extract)


def _client(app, transport=None):
    from app.services.parser_client import ParserClient

    return ParserClient("http://broker", TOKEN, transport=transport or httpx.ASGITransport(app=app))


async def test_a_reservation_waits_for_a_document_that_is_slow_to_read():
    from parser_runner.contract import UploadPart
    from parser_runner.main import create_app
    from tests.parser_runner_helpers import LocalContractRuntime

    app = create_app(runtime=LocalContractRuntime(), token=TOKEN)
    async with app.router.lifespan_context(app):
        async with _client(app).reserve(_header()) as reservation:
            await asyncio.sleep(5.5)  # storage and the key service; the window was 5 s
            result = await reservation.execute((UploadPart(b"Report", "text/plain", "a.txt"),))
    assert result.text == "Report"


async def test_an_unused_reservation_still_frees_its_slot(monkeypatch):
    from parser_runner import main

    monkeypatch.setattr(main, "UNUSED_RESERVATION_SECONDS", 0.05)
    app = broker()
    async with app.router.lifespan_context(app):
        async with _client(app).reserve(_header()):
            async with asyncio.timeout(5):
                while app.state.scheduler.snapshot().active:
                    await asyncio.sleep(0.01)


@pytest.mark.parametrize("error", [ValueError, KeyError, TypeError])
async def test_the_callers_own_error_is_not_reported_as_parser_unavailable(error):
    app = broker()
    async with app.router.lifespan_context(app):
        with pytest.raises(error, match="caller"):
            async with _client(app).reserve(_header()):
                raise error("caller")
        assert app.state.scheduler.snapshot().active == 0


@pytest.mark.parametrize("failure", ["status", "network"])
async def test_a_failed_clean_up_keeps_the_jobs_result(failure):
    from parser_runner.contract import UploadPart
    from parser_runner.main import create_app
    from tests.parser_runner_helpers import LocalContractRuntime

    app = create_app(runtime=LocalContractRuntime(), token=TOKEN)

    class FailingDelete(httpx.ASGITransport):
        async def handle_async_request(self, request):
            if request.method != "DELETE":
                return await super().handle_async_request(request)
            if failure == "network":
                raise httpx.ConnectError("synthetic")
            return httpx.Response(503, request=request)

    async with app.router.lifespan_context(app):
        async with _client(app, FailingDelete(app=app)).reserve(_header()) as reservation:
            result = await reservation.execute((UploadPart(b"Report", "text/plain", "a.txt"),))
            await reservation.close()  # documents.py closes early, before its next step
    assert result.text == "Report"
