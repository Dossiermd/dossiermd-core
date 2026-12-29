"""Private service. Never mount this application in the patient API."""

from __future__ import annotations

import asyncio
import hmac
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from parser_runner.contract import (
    META_MAX,
    FrameReader,
    JobHeader,
    ParserCode,
    ParserFailure,
    decode_header,
    failure_status,
    read_parts,
    request_wire_limit,
    wire_limit,
)
from parser_runner.observer import record
from parser_runner.scheduler import Reservation, Scheduler


class ErrorDetail(BaseModel):
    code: ParserCode
    message: str


class ErrorOut(BaseModel):
    detail: ErrorDetail


class ReservationOut(BaseModel):
    job_id: UUID


@dataclass
class Binding:
    reservation: Reservation
    header: JobHeader
    service: str
    lock: asyncio.Lock
    used: bool = False
    timer: asyncio.Task | None = None
    task: asyncio.Task | None = None


async def authenticate(request: Request) -> str:
    expected = request.app.state.token
    supplied = request.headers.get("authorization", "")
    if len(expected.encode()) < 32 or not hmac.compare_digest(
        supplied.encode(), ("Bearer " + expected).encode()
    ):
        raise HTTPException(401, "Unauthorized")
    return "application"


async def bounded_metadata(request: Request) -> bytes:
    value = bytearray()
    async for chunk in request.stream():
        if len(value) + len(chunk) > META_MAX:
            raise ParserFailure(ParserCode.input_limit_exceeded)
        value.extend(chunk)
    record("body-limit", "parser:metadata")
    return bytes(value)


async def close_binding(app: FastAPI, binding: Binding) -> None:
    async with binding.lock:
        try:
            await app.state.runtime.cancel(binding.reservation.job_id)
        except BaseException:
            app.state.scheduler.available = False
            raise
        else:
            await binding.reservation.close()
            app.state.bindings.pop(binding.reservation.job_id, None)
            if binding.timer is not None and binding.timer is not asyncio.current_task():
                binding.timer.cancel()


# How long a reservation may wait for its job. The app opens it before it reads and decrypts
# the document, so slow storage or a slow key service must fit; a dead caller holds a slot
# no longer than this.
UNUSED_RESERVATION_SECONDS = 30


async def expire_binding(app: FastAPI, binding: Binding) -> None:
    await asyncio.sleep(min(UNUSED_RESERVATION_SECONDS, binding.header.limits.wall_seconds))
    if not binding.used:
        await close_binding(app, binding)
        return
    remaining = binding.header.limits.wall_seconds - (
        app.state.scheduler.clock() - binding.reservation.activated_at
    )
    await asyncio.sleep(max(0, remaining))
    if binding.task:
        binding.task.cancel()
    await close_binding(app, binding)


async def reserve_capacity(request: Request, header: JobHeader, wait: bool):
    return await Scheduler.reserve(request.app.state.scheduler, header.family_id, wait=wait)


async def read_payload(reader: FrameReader, header: JobHeader):
    parts = await read_parts(reader, header)
    record("body-limit", "parser:payload")
    record("parser.execute", "parser:validated")
    return parts


async def collect_result(runtime, header: JobHeader, parts, job_id: UUID) -> bytes:
    output = bytearray()
    async for chunk in runtime.execute(header, parts, job_id=job_id):
        if len(output) + len(chunk) > wire_limit(header):
            raise ParserFailure(ParserCode.input_limit_exceeded)
        output.extend(chunk)
    record("decoded-limit", "parser:result")
    return bytes(output)


async def cancel_binding(app, binding, service):
    record("parser.cancel", "parser:binding")
    if binding is not None:
        if binding.service != service:
            raise HTTPException(401, "Unauthorized")
        if binding.task is not None and binding.task is not asyncio.current_task():
            binding.task.cancel()
        await close_binding(app, binding)


async def reserve(request: Request, service: str = Depends(authenticate)):
    if not request.app.state.scheduler.available:
        raise ParserFailure(ParserCode.parser_unavailable)
    header = decode_header(await bounded_metadata(request))
    wait = request.query_params.get("wait", "true")
    if wait not in ("true", "false"):
        raise ParserFailure(ParserCode.invalid_request)
    task = asyncio.create_task(reserve_capacity(request, header, wait == "true"))

    async def disconnected():
        while True:
            if (await request.receive())["type"] == "http.disconnect":
                return

    monitor = asyncio.create_task(disconnected())
    try:
        done, _ = await asyncio.wait((task, monitor), return_when=asyncio.FIRST_COMPLETED)
        if task not in done:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise ParserFailure(ParserCode.parser_unavailable)
        r = await task
    except TimeoutError:
        raise ParserFailure(ParserCode.parser_busy) from None
    except BaseException:
        if task.done() and not task.cancelled() and task.exception() is None:
            await task.result().close()
        else:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        raise
    finally:
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)
    binding = Binding(r, header, service, asyncio.Lock())
    request.app.state.bindings[r.job_id] = binding
    binding.timer = asyncio.create_task(expire_binding(request.app, binding))
    return JSONResponse({"job_id": str(r.job_id)}, status_code=201)


async def execute(job_id: UUID, request: Request, service: str = Depends(authenticate)):
    app = request.app
    binding = app.state.bindings.get(job_id)
    if not app.state.scheduler.available or binding is None or binding.service != service:
        raise ParserFailure(ParserCode.parser_unavailable)
    async with binding.lock:
        if binding.used or binding.reservation.closed:
            raise ParserFailure(ParserCode.invalid_request)
        binding.used = True
        binding.task = asyncio.current_task()

    header = binding.header
    try:
        remaining = header.limits.wall_seconds - (
            app.state.scheduler.clock() - binding.reservation.activated_at
        )
        async with asyncio.timeout(max(0, remaining)):
            reader = FrameReader(request.stream(), total_max=request_wire_limit(header))
            actual = decode_header(await reader.read_frame(maximum=META_MAX))
            if actual != header:
                raise ParserFailure(ParserCode.invalid_request)
            parts = await read_payload(reader, header)
            output = await collect_result(app.state.runtime, header, parts, job_id)
        return Response(bytes(output), media_type="application/octet-stream")
    except TimeoutError:
        raise ParserFailure(ParserCode.parser_unavailable) from None
    finally:
        cleanup = asyncio.create_task(close_binding(app, binding))
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await cleanup
            raise


async def cancel(job_id: UUID, request: Request, service: str = Depends(authenticate)):
    app = request.app
    binding = app.state.bindings.get(job_id)
    await cancel_binding(app, binding, service)
    return Response(status_code=204)


def create_app(*, runtime=None, token: str | None = None) -> FastAPI:
    if runtime is None:
        # "process" is the single-machine sidecar (ADR-0068); the default is the dedicated
        # parser host's fresh container per job (ADR-0047).
        if os.environ.get("DM_PARSER_RUNTIME", "container") == "process":
            from parser_runner.process_runtime import ProcessRuntime

            runtime = ProcessRuntime(sweep=True)
        else:
            from parser_runner.runtime import ContainerRuntime

            runtime = ContainerRuntime(os.environ.get("DM_PARSER_IMAGE", ""))

    @asynccontextmanager
    async def lifespan(app):
        app.state.scheduler.available = False
        await runtime.recover()
        app.state.scheduler.available = True
        try:
            yield
        finally:
            app.state.scheduler.available = False
            for binding in tuple(app.state.bindings.values()):
                await close_binding(app, binding)
            await runtime.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.policy_service = "parser-runner"
    app.state.runtime, app.state.token = (
        runtime,
        token if token is not None else os.environ.get("DM_PARSER_RUNNER_TOKEN", ""),
    )
    app.state.scheduler, app.state.bindings = Scheduler(), {}
    app.state.scheduler.available = False

    @app.exception_handler(ParserFailure)
    async def refusal(request, exc):
        status = failure_status(exc.code)
        headers = (
            {"Retry-After": "1" if exc.code == ParserCode.parser_busy else "5"}
            if status == 503
            else None
        )
        return JSONResponse({"detail": exc.detail}, status_code=status, headers=headers)

    responses = {
        400: {"model": ErrorOut, "description": "Invalid parser request."},
        413: {"model": ErrorOut, "description": "Processing limit exceeded."},
        422: {"description": "Invalid job identifier."},
        503: {
            "model": ErrorOut,
            "description": "Retryable parser admission or infrastructure refusal.",
        },
    }
    app.add_api_route(
        "/parser/v1/reservations",
        reserve,
        methods=["POST"],
        status_code=201,
        response_model=ReservationOut,
        responses=responses,
    )
    app.add_api_route(
        "/parser/v1/jobs/{job_id}",
        execute,
        methods=["POST"],
        response_class=Response,
        responses={
            **responses,
            200: {"description": "Bounded binary document frames with terminal success."},
        },
    )
    app.add_api_route(
        "/parser/v1/jobs/{job_id}", cancel, methods=["DELETE"], status_code=204, responses=responses
    )
    from app.route_freeze import freeze_routes

    freeze_routes(app)
    return app
