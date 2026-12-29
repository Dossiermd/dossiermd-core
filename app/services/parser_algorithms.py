"""Async route parsing through the authenticated runner; no local decoder escape."""

import datetime
import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any, cast
from uuid import UUID

from app.config import get_settings
from app.services import parser_client
from app.services.extract import CandidateResult
from app.services.voice_intent import MemberVocab, ParsedIntent, SupplementVocab
from parser_runner.algorithms import HealthResult
from parser_runner.contract import (
    JobHeader,
    JobLimits,
    Operation,
    ParserCode,
    ParserFailure,
    UploadPart,
)


def route_header(family_id: UUID) -> JobHeader:
    settings = get_settings()
    return JobHeader(
        family_id=family_id,
        operation=Operation.route_import,
        limits=JobLimits(
            input_file_bytes=min(settings.max_upload_mb, 25) * 1024**2,
            input_total_bytes=min(settings.max_upload_mb, 25) * 1024**2,
            wall_seconds=min(settings.parser_sandbox_timeout_seconds, 120),
        ),
    )


@asynccontextmanager
async def route_reservation(family_id: UUID) -> AsyncIterator[parser_client.ClientReservation]:
    header = route_header(family_id)
    async with parser_client.ParserClient.reserve(
        parser_client.get_parser_client(), header
    ) as reservation:
        yield reservation


async def parse_route_isolated(
    data: bytes, *, family_id: UUID, reservation: parser_client.ClientReservation | None = None
) -> dict[str, Any] | None:
    if reservation is None:
        async with route_reservation(family_id) as active:
            return await parse_route_isolated(data, family_id=family_id, reservation=active)
    if reservation.header != route_header(family_id):
        raise ParserFailure(ParserCode.invalid_request)
    result = await parser_client.ClientReservation.execute(
        reservation, (UploadPart(data, "application/octet-stream", "route"),)
    )
    return cast(dict[str, Any] | None, result)


def health_header(family_id: UUID, format: str | None) -> JobHeader:
    settings = get_settings()
    return JobHeader(
        family_id=family_id,
        operation=Operation.health_import,
        algorithm_options={"format": format},
        limits=JobLimits(
            input_file_bytes=min(settings.max_upload_mb, 25) * 1024**2,
            input_total_bytes=min(settings.max_upload_mb, 25) * 1024**2,
            output_total_bytes=min(settings.max_unpacked_mb, 100) * 1024**2,
            max_files=min(settings.max_zip_files, 200),
            wall_seconds=min(settings.parser_sandbox_timeout_seconds, 120),
        ),
    )


@asynccontextmanager
async def health_reservation(
    family_id: UUID, format: str | None
) -> AsyncIterator[parser_client.ClientReservation]:
    async with parser_client.ParserClient.reserve(
        parser_client.get_parser_client(), health_header(family_id, format)
    ) as reservation:
        yield reservation


async def parse_health_isolated(
    data: bytes,
    *,
    family_id: UUID,
    format: str | None,
    reservation: parser_client.ClientReservation | None = None,
) -> HealthResult:
    if reservation is None:
        async with health_reservation(family_id, format) as active:
            return await parse_health_isolated(
                data, family_id=family_id, format=format, reservation=active
            )
    if reservation.header != health_header(family_id, format):
        raise ParserFailure(ParserCode.invalid_request)
    return cast(
        HealthResult,
        await parser_client.ClientReservation.execute(
            reservation, (UploadPart(data, "application/octet-stream", "health"),)
        ),
    )


def candidate_header(
    family_id: UUID, *, mode: str = "extract", day_first: bool = True, payload: bool = False
) -> JobHeader:
    return JobHeader(
        family_id=family_id,
        operation=Operation.candidates,
        algorithm_options={"mode": mode, "day_first": day_first},
        part_count=2 if payload else 1,
        limits=JobLimits(
            max_files=2,
            input_file_bytes=4 * 1024**2,
            input_total_bytes=4 * 1024**2 + 200000,
            wall_seconds=min(get_settings().parser_sandbox_timeout_seconds, 120),
        ),
    )


_TEXT_BYTES = 4 * 1024**2
#: One piece of an over-long line. At most 8,000 characters (32,000 UTF-8 bytes), so a reading
#: that spans two pieces still fits the reader's context. The first of these that is possible:
#: the whole rest; a cut after a sentence or row; a cut between a unit or a plain word and a
#: capitalised word (never inside "Blood Pressure" or "27 May"); after a space; anywhere.
_LINE_PIECE = re.compile(
    r".{1,8000}\Z"
    r"|.{1,7999}(?<=[.;|])\s(?=[A-Z])"
    r"|.{1,7000}\s[^\sA-Z\d]\S{0,900}\s(?=[A-Z][a-z])"
    r"|.{1,7999}\s|.{1,8000}",
    re.DOTALL,
)


def _short_lines(line: str) -> str:
    """A line the reader would refuse (a clinical document's section, a minified file), split."""
    return "\n".join(piece for part in line.splitlines() for piece in _LINE_PIECE.findall(part))


async def _candidates(
    text: str,
    payload: bytes | None,
    *,
    family_id: UUID,
    mode: str,
    day_first: bool = True,
    wait: bool = False,
    reservation: parser_client.ClientReservation | None = None,
) -> CandidateResult:
    from app.services.parser_limits import CONTEXT_BYTES, MAX_SECOND_READER_BYTES, admit_text

    admit_text(text, _TEXT_BYTES)
    text = "\n".join(
        _short_lines(line) if len(line.encode("utf-8")) > CONTEXT_BYTES else line
        for line in text.split("\n")
    )
    # The added line breaks can pass the limit by a few hundred bytes.
    text = text.encode("utf-8")[:_TEXT_BYTES].decode("utf-8", "ignore")
    if not text:
        return CandidateResult((), (), None)  # e.g. a photo without text: nothing to read
    # Optional corrupt/oversized stored content is discarded, never a partial JSON prefix.
    if payload is not None and len(payload) > MAX_SECOND_READER_BYTES:
        payload = None
    if mode == "second_read" and payload is None:
        payload = b"{}"
    header = candidate_header(
        family_id, mode=mode, day_first=day_first, payload=payload is not None
    )
    if reservation is None:
        async with parser_client.ParserClient.reserve(
            parser_client.get_parser_client(), header, wait=wait
        ) as active:
            return await _candidates(
                text,
                payload,
                family_id=family_id,
                mode=mode,
                day_first=day_first,
                reservation=active,
            )
    if reservation.header != header:
        raise ParserFailure(ParserCode.invalid_request)
    parts: tuple[UploadPart, ...] = (UploadPart(text.encode("utf-8"), "text/plain", "text"),)
    if payload is not None:
        parts += (UploadPart(payload, "application/json", "candidates"),)
    return cast(CandidateResult, await parser_client.ClientReservation.execute(reservation, parts))


async def extract_candidates_isolated(
    text: str,
    *,
    family_id: UUID,
    day_first: bool = True,
    wait: bool = False,
    reservation: parser_client.ClientReservation | None = None,
) -> CandidateResult:
    """``wait``: queue for the family's one parser slot, for work no request is waiting on."""
    return await _candidates(
        text,
        None,
        family_id=family_id,
        day_first=day_first,
        wait=wait,
        mode="extract",
        reservation=reservation,
    )


async def second_read_candidates_isolated(
    text: str,
    payload: bytes,
    *,
    family_id: UUID,
    wait: bool = False,
    reservation: parser_client.ClientReservation | None = None,
) -> CandidateResult:
    return await _candidates(
        text, payload, family_id=family_id, mode="second_read", wait=wait, reservation=reservation
    )


async def review_candidates_isolated(
    text: str,
    payload: bytes | None,
    *,
    family_id: UUID,
    day_first: bool = True,
    reservation: parser_client.ClientReservation | None = None,
) -> CandidateResult:
    return await _candidates(
        text,
        payload,
        family_id=family_id,
        day_first=day_first,
        mode="review",
        reservation=reservation,
    )


def voice_header(family_id: UUID, operation: Operation) -> JobHeader:
    return JobHeader(
        family_id=family_id,
        operation=operation,
        limits=JobLimits(
            input_file_bytes=16 * 1024**2,
            input_total_bytes=16 * 1024**2,
            wall_seconds=min(get_settings().parser_sandbox_timeout_seconds, 120),
        ),
    )


async def _voice(data: dict[str, Any], *, family_id: UUID, operation: Operation) -> object:
    from parser_runner.algorithms import voice_json

    payload = voice_json(data)
    async with parser_client.ParserClient.reserve(
        parser_client.get_parser_client(), voice_header(family_id, operation), wait=False
    ) as active:
        return await parser_client.ClientReservation.execute(
            active, (UploadPart(payload, "application/json", "voice"),)
        )


async def resolve_voice_member_isolated(
    text: str,
    members: Sequence[MemberVocab],
    *,
    family_id: UUID,
) -> UUID | None:
    result = await _voice(
        {"text": text, "members": members}, family_id=family_id, operation=Operation.voice_member
    )
    if result is not None and result not in {m.id for m in members}:
        raise ParserFailure(ParserCode.parser_unavailable)
    return cast(UUID | None, result)


async def parse_voice_isolated(
    hypotheses: Sequence[str],
    *,
    family_id: UUID,
    supplements: list[SupplementVocab],
    members: list[MemberVocab],
    custom_metrics: list[str],
    now: datetime.datetime,
    unit_system: str,
    temperature_unit: str,
) -> tuple[str, list[ParsedIntent]]:
    result = await _voice(
        {
            "hypotheses": hypotheses,
            "supplements": supplements,
            "members": members,
            "custom_metrics": custom_metrics,
            "now": {"iso": now.isoformat(), "zone": getattr(now.tzinfo, "key", None)},
            "unit_system": unit_system,
            "temperature_unit": temperature_unit,
        },
        family_id=family_id,
        operation=Operation.voice_parse,
    )
    transcript, actions = cast(tuple[str, list[ParsedIntent]], result)
    member_ids, supplement_ids = {m.id for m in members}, {s.id for s in supplements}
    if transcript and transcript not in hypotheses:
        raise ParserFailure(ParserCode.parser_unavailable)
    for action in actions:
        if (
            (action.member_id is not None and action.member_id not in member_ids)
            or (action.supplement_id is not None and action.supplement_id not in supplement_ids)
            or any(c.id not in supplement_ids for c in action.candidates)
        ):
            raise ParserFailure(ParserCode.parser_unavailable)
    return transcript, actions


async def validate_voice_hint_isolated(
    text: str,
    supplements: list[SupplementVocab],
    hint: str,
    *,
    family_id: UUID,
    now: datetime.datetime,
) -> ParsedIntent | None:
    result = await _voice(
        {
            "hypotheses": [text],
            "supplements": supplements,
            "members": [],
            "custom_metrics": [],
            "now": {"iso": now.isoformat(), "zone": getattr(now.tzinfo, "key", None)},
            "unit_system": "metric",
            "temperature_unit": "C",
            "llm_hint": hint,
        },
        family_id=family_id,
        operation=Operation.voice_parse,
    )
    transcript, actions = cast(tuple[str, list[ParsedIntent]], result)
    ids = {s.id for s in supplements}
    if (
        transcript != text
        or len(actions) != 1
        or any(
            (a.supplement_id is not None and a.supplement_id not in ids)
            or a.member_id is not None
            or any(c.id not in ids for c in a.candidates)
            for a in actions
        )
    ):
        raise ParserFailure(ParserCode.parser_unavailable)
    return actions[0] if actions[0].kind != "unknown" else None
