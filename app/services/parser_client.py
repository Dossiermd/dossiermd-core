"""Authenticated async transport to the fixed private parser service."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING
from uuid import UUID

import httpcore
import httpx
from httpcore._backends.auto import AutoBackend

from app.services.admission_observer import record
from app.services.net_guard import resolve_private_service_url
from parser_runner.contract import (
    META_MAX,
    FrameReader,
    JobHeader,
    Operation,
    ParserCode,
    ParserFailure,
    ParserProtocolFailure,
    UploadPart,
    decode_metadata,
    encode_parts,
    fields,
    frame,
    header_metadata,
    read_result,
    wire_limit,
)

if TYPE_CHECKING:
    from app.config import Settings

logger = logging.getLogger(__name__)


class PinnedBackend:
    """httpcore retains the original TLS SNI/certificate hostname."""

    def __init__(self, addresses: tuple[str, ...], backend=None):
        self.addresses, self.backend = addresses, backend or AutoBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        for address in self.addresses:
            try:
                return await self.backend.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (OSError, httpcore.ConnectError, httpcore.ConnectTimeout):
                continue
        raise httpcore.ConnectError("private service unavailable")

    async def connect_unix_socket(self, *args, **kwargs):
        raise httpcore.ConnectError("unsupported transport")

    async def sleep(self, seconds):
        await asyncio.sleep(seconds)


class ParserClient:
    def __init__(
        self,
        url: str,
        token: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        allow_loopback: bool = False,
        allow_http: bool = False,
        staging_observer: Callable[[int], None] | None = None,
    ):
        self.staging_observer = staging_observer
        self.url, self.token, self.transport = url.rstrip("/"), token, transport
        self.allow_loopback, self.allow_http = allow_loopback, allow_http

    @asynccontextmanager
    async def reserve(self, header: JobHeader, *, wait: bool = True):
        if not self.url or len(self.token.encode()) < 32:
            raise ParserFailure(ParserCode.parser_unavailable)
        transport = self.transport
        if transport is None:
            try:
                addresses = await resolve_private_service_url(
                    self.url, allow_loopback=self.allow_loopback, allow_http=self.allow_http
                )
            except ValueError:
                raise ParserFailure(ParserCode.parser_unavailable) from None
            transport = httpx.AsyncHTTPTransport(trust_env=False, verify=True, retries=0)
            transport._pool = httpcore.AsyncConnectionPool(network_backend=PinnedBackend(addresses))
        async with httpx.AsyncClient(
            base_url=self.url,
            headers={"Authorization": "Bearer " + self.token},
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(245, connect=5),
        ) as http:
            # Only the set-up is a parser problem: an error from the caller's body is its own.
            try:
                async with http.stream(
                    "POST",
                    "/parser/v1/reservations",
                    params={"wait": str(wait).lower()},
                    content=header_metadata(header),
                ) as response:
                    await check_response(response, expected=201)
                    reader = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(reader) + len(chunk) > META_MAX:
                            raise ParserFailure(ParserCode.parser_unavailable)
                        reader.extend(chunk)
                    value = fields(decode_metadata(bytes(reader)), {"job_id"}, {"job_id"})
                    reservation = ClientReservation(
                        http, UUID(value["job_id"]), header, staging_observer=self.staging_observer
                    )
            except (ParserProtocolFailure, httpx.HTTPError, ValueError, KeyError, TypeError):
                raise ParserFailure(ParserCode.parser_unavailable) from None
            try:
                record("parser.admission", "parser:reserved")
                yield reservation
            finally:
                cleanup = asyncio.create_task(reservation.close())
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    await cleanup
                    raise


async def check_response(response: httpx.Response, *, expected: int) -> None:
    if response.status_code == expected:
        return
    data = bytearray()
    async for chunk in response.aiter_bytes():
        if len(data) + len(chunk) > META_MAX:
            raise ParserFailure(ParserCode.parser_unavailable)
        data.extend(chunk)
    try:
        value = decode_metadata(bytes(data))
        code = ParserCode(value["detail"]["code"])
    except (ParserFailure, ValueError, KeyError, TypeError):
        code = ParserCode.parser_unavailable
    if code in (ParserCode.parser_busy, ParserCode.parser_unavailable):
        record("parser.admission", "parser:refused")
    raise ParserFailure(code)


class ClientReservation:
    def __init__(
        self,
        http: httpx.AsyncClient,
        job_id: UUID,
        header: JobHeader,
        *,
        staging_observer: Callable[[int], None] | None = None,
    ):
        self.staging_observer = staging_observer
        self.http, self.job_id, self.header = http, job_id, header
        self.used = False

    async def execute(self, parts: tuple[UploadPart, ...]):
        if self.used:
            raise ParserFailure(ParserCode.invalid_request)
        self.used = True

        async def body():
            yield frame(header_metadata(self.header))
            for chunk in encode_parts(self.header, parts):
                yield chunk

        try:
            async with asyncio.timeout(self.header.limits.wall_seconds):
                async with self.http.stream(
                    "POST", f"/parser/v1/jobs/{self.job_id}", content=body()
                ) as response:
                    await check_response(response, expected=200)
                    result = await read_result(
                        FrameReader(response.aiter_bytes(), total_max=wire_limit(self.header)),
                        self.header,
                        staging_observer=self.staging_observer,
                    )
                    if self.header.operation == Operation.image_sanitize:
                        record("parser.image", "parser:image-validated")
                    elif self.header.operation == Operation.dicom_preview:
                        record("parser.dicom", "parser:dicom-validated")
                    elif self.header.operation == Operation.image_strip:
                        record("parser.image_strip", "parser:image-strip-validated")
                    record("body-limit", "parser:acknowledged")
                    record("decoded-limit", "parser:validated")
                    if self.header.operation == Operation.upload_prepare:
                        record("parser.preparation", "parser:prepared")
                    if self.header.operation == Operation.route_import:
                        record("parser.route", "parser:route-validated")
                    if self.header.operation == Operation.health_import:
                        record("parser.health", "parser:health-validated")
                    if self.header.operation == Operation.candidates:
                        record("parser.candidates", "parser:candidates-validated")
                    if self.header.operation == Operation.voice_member:
                        record("parser.voice_member", "parser:voice-member-validated")
                    if self.header.operation == Operation.voice_parse:
                        record("parser.voice", "parser:voice-validated")
                    return result
        except (
            ParserProtocolFailure,
            httpx.HTTPError,
            TimeoutError,
            ValueError,
            KeyError,
            TypeError,
        ):
            raise ParserFailure(ParserCode.parser_unavailable) from None

    async def close(self) -> None:
        """Give the slot back early. Best effort: the runner frees it by itself after a job or
        an unused reservation, so a failed clean-up never replaces the job's result."""
        try:
            response = await self.http.delete(f"/parser/v1/jobs/{self.job_id}")
            await check_response(response, expected=204)
        except (httpx.HTTPError, ParserFailure) as exc:
            logger.warning("parser reservation not released (%s)", type(exc).__name__)


def get_parser_client() -> ParserClient:
    from app.config import get_settings

    settings = get_settings()
    if not settings.parser_sandbox:
        raise ParserFailure(ParserCode.parser_unavailable)
    return ParserClient(
        settings.parser_runner_url,
        settings.parser_runner_token.get_secret_value(),
        allow_loopback=settings.environment.lower() == "development",
        # A hosted runner is on another host and must use HTTPS (validate_for_production); a
        # self-hosted one is the sidecar on an internal Compose network (ADR-0068).
        allow_http=settings.deployment_kind != "hosted",
    )


@asynccontextmanager
async def extraction_reservation(
    family_id: UUID, *, want_pages: bool = False, max_pages: int = 8, wait: bool = True
):
    from app.config import get_settings
    from parser_runner.contract import JobLimits

    settings = get_settings()
    if not settings.parser_sandbox:
        raise ParserFailure(ParserCode.parser_unavailable)
    header = JobHeader(
        family_id=family_id,
        want_pages=want_pages,
        max_pages=max_pages,
        limits=JobLimits(
            input_file_bytes=min(settings.max_upload_mb, 25) * 1024**2,
            wall_seconds=min(settings.parser_sandbox_timeout_seconds, 120),
        ),
    )
    async with ParserClient.reserve(get_parser_client(), header, wait=wait) as reservation:
        yield reservation


def upload_limits(settings: Settings) -> dict[str, int]:
    """What one upload may hold: the files it sends, each file, and all of them together.
    ``GET /families/{id}/usage`` states the same figures, so a client can refuse before sending."""
    return {
        "max_files": min(settings.max_zip_files, 200),
        "input_file_bytes": min(settings.max_upload_mb, 25) * 1024**2,
        "input_total_bytes": min(settings.max_unpacked_mb, 100) * 1024**2,
    }


def preparation_header(
    family_id: UUID, part_count: int, *, preserve_protected: bool = False
) -> JobHeader:
    from app.config import get_settings
    from parser_runner.contract import JobLimits, Operation

    settings = get_settings()
    if min(settings.max_zip_files, settings.max_upload_mb, settings.max_unpacked_mb) <= 0:
        raise ParserFailure(ParserCode.input_limit_exceeded)
    return JobHeader(
        family_id=family_id,
        operation=Operation.upload_prepare,
        part_count=part_count,
        preserve_protected=preserve_protected,
        limits=JobLimits(
            **upload_limits(settings),
            output_file_bytes=min(settings.max_upload_mb, 25) * 1024**2,
            output_total_bytes=min(settings.max_unpacked_mb, 100) * 1024**2,
            wall_seconds=min(settings.parser_sandbox_timeout_seconds, 120),
        ),
    )


@asynccontextmanager
async def preparation_reservation(
    family_id: UUID, part_count: int, *, preserve_protected: bool = False
) -> AsyncIterator[ClientReservation]:
    header = preparation_header(family_id, part_count, preserve_protected=preserve_protected)
    async with ParserClient.reserve(get_parser_client(), header) as reservation:
        yield reservation
