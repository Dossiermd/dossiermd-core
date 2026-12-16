"""Closed candidate/voice frames and authenticated parent adapters."""

import datetime
import io
import json
from dataclasses import asdict
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from app.services.extract import Candidate
from app.services.parser_algorithms import candidate_header, voice_header
from parser_runner.algorithms import encode_algorithm_result, voice_json
from parser_runner.contract import (
    FrameReader,
    Operation,
    ParserFailure,
    UploadPart,
    encode_parts,
    frame,
    header_metadata,
    metadata,
    read_result,
)

pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize("dose", [float("inf"), float("-inf"), float("nan")])
def test_voice_json_refuses_nonfinite_vocabulary_before_encoding(monkeypatch, dose):
    from app.services.voice_intent import SupplementVocab
    from parser_runner.contract import ParserCode

    payload = {"supplements": [SupplementVocab(UUID(int=1), "SECRET", "supplement", dose, "mg")]}

    def unexpected_encode(*args, **kwargs):
        pytest.fail("Non-finite vocabulary reached the JSON encoder")

    monkeypatch.setattr(json.JSONEncoder, "iterencode", unexpected_encode)
    with pytest.raises(ParserFailure) as exc:
        voice_json(payload)
    assert exc.value.code == ParserCode.parser_unavailable
    assert str(exc.value) == "parser_unavailable"


async def worker(header, parts):
    from app.services.sandbox_worker import run

    async def source():
        yield frame(header_metadata(header))
        for chunk in encode_parts(header, parts):
            yield chunk

    output = io.BytesIO()
    await run(source(), output)

    async def result():
        yield output.getvalue()

    return await read_result(FrameReader(result()), header)


@pytest.mark.parametrize("mode", ["extract", "review", "second_read"])
async def test_candidate_worker_modes_roundtrip(mode):
    payload = (
        json.dumps(
            {
                "measurements": [
                    {
                        "metric_type": "weight",
                        "value": 82,
                        "value2": None,
                        "unit": "kg",
                        "label": "old",
                        "source": "llm",
                        "confidence": 0.5,
                    }
                ]
            }
        ).encode()
        if mode == "review"
        else b'{"measurements":[{"metric_type":"weight","value":82,"unit":"kg"}]}'
    )
    header = candidate_header(UUID(int=1), mode=mode, payload=mode != "extract")
    parts = (UploadPart(b"Weight 82 kg", "text/plain", "text"),)
    if mode != "extract":
        parts += (UploadPart(payload, "application/json", "candidate"),)
    result = await worker(header, parts)
    assert result.measurements[0].value == 82
    assert (
        result.measurements[0].source
        == {"extract": "regex", "review": "both", "second_read": "llm"}[mode]
    )


@pytest.mark.parametrize(
    "mutation",
    [
        "count",
        "unknown",
        "nan",
        "nested",
        "wrong_type",
        "missing_terminal",
        "oversized",
        "date",
        "kind",
    ],
)
async def test_candidate_compromised_output_is_rejected(mutation):
    header = candidate_header(UUID(int=1))
    head = dict(type="algorithm", kind="candidates", measurements=1, labs=0, document_date=None)
    row = asdict(Candidate("weight", 82, None, "kg", "Weight 82 kg"))
    if mutation == "count":
        head["measurements"] = 2001
    elif mutation == "unknown":
        row["extra"] = 1
    elif mutation == "nan":
        row["value"] = float("nan")
    elif mutation == "nested":
        row["context"] = [[]]
    elif mutation == "wrong_type":
        row["value"] = "82"
    elif mutation == "date":
        head["document_date"] = "bad"
    elif mutation == "kind":
        head["kind"] = "voice_parse"
    elif mutation == "oversized":
        row["context"] = "x" * 65537

    async def chunks():
        yield frame(metadata(head))
        yield frame(json.dumps(row).encode())
        if mutation != "missing_terminal":
            yield frame(metadata({"type": "success"}))

    with pytest.raises(ParserFailure):
        await read_result(FrameReader(chunks()), header)


@pytest.mark.parametrize(
    "zone,instant",
    [
        ("Europe/London", "2026-10-25T12:00:00+00:00"),
        ("Asia/Kathmandu", "2026-10-16T12:00:00+05:45"),
    ],
)
async def test_voice_worker_keeps_calendar_zone(zone, instant):
    now = datetime.datetime.fromisoformat(instant).astimezone(ZoneInfo(zone))
    data = dict(
        hypotheses=["weight 82 kg yesterday at 8 am"],
        supplements=[],
        members=[],
        custom_metrics=[],
        now={"iso": now.isoformat(), "zone": zone},
        unit_system="metric",
        temperature_unit="C",
    )
    result = await worker(
        voice_header(UUID(int=1), Operation.voice_parse),
        (UploadPart(voice_json(data), "application/json", "voice"),),
    )
    action = result[1][0]
    expected = datetime.datetime.combine(
        now.date() - datetime.timedelta(days=1), datetime.time(8), ZoneInfo(zone)
    )
    assert action.occurred_at == expected
    assert action.occurred_at.utcoffset() == expected.utcoffset()


@pytest.mark.parametrize("operation", [Operation.voice_member, Operation.voice_parse])
async def test_voice_rejects_returned_foreign_vocabulary_id(
    configured_parser_client, monkeypatch, operation
):
    from app.services import parser_algorithms, parser_client
    from app.services.voice_intent import ParsedIntent
    from tests.parser_runner_helpers import ScriptedTransport

    result = (
        UUID(int=2)
        if operation == Operation.voice_member
        else ("weight 82", [ParsedIntent(kind="measurement", member_id=UUID(int=2), value=82)])
    )
    raw = b"".join(encode_algorithm_result(result, voice_header(UUID(int=1), operation)))
    client = parser_client.ParserClient(
        "http://parser-unit", "t" * 32, transport=ScriptedTransport(result=raw)
    )
    monkeypatch.setattr(parser_client, "get_parser_client", lambda: client)
    with pytest.raises(ParserFailure, match="parser_unavailable"):
        if operation == Operation.voice_member:
            await parser_algorithms.resolve_voice_member_isolated(
                "weight 82", [], family_id=UUID(int=1)
            )
        else:
            await parser_algorithms.parse_voice_isolated(
                ("weight 82",),
                family_id=UUID(int=1),
                supplements=[],
                members=[],
                custom_metrics=[],
                now=datetime.datetime(2026, 10, 16, tzinfo=datetime.UTC),
                unit_system="metric",
                temperature_unit="C",
            )


@pytest.mark.parametrize("mutation", ["six", "unknown", "naive", "numeric", "wrong_type"])
async def test_voice_request_shape_is_closed(mutation):
    from parser_runner.algorithms import voice_operation

    data = dict(
        hypotheses=["weight 82"],
        supplements=[],
        members=[],
        custom_metrics=[],
        now={"iso": "2026-10-16T12:00:00+00:00", "zone": "Europe/London"},
        unit_system="metric",
        temperature_unit="C",
    )
    if mutation == "six":
        data["hypotheses"] *= 6
    elif mutation == "unknown":
        data["module"] = "arbitrary"
    elif mutation == "naive":
        data["now"]["iso"] = "2026-10-16T12:00:00"
    elif mutation == "numeric":
        data["supplements"] = [
            {
                "id": str(UUID(int=2)),
                "name": "Vitamin D",
                "kind": "supplement",
                "dose": float("inf"),
                "dose_unit": "mg",
            }
        ]
    else:
        data["members"] = {}
    with pytest.raises(ParserFailure):
        voice_operation(json.dumps(data).encode(), Operation.voice_parse)


@pytest.mark.parametrize(
    "mutation",
    [
        "count",
        "unknown",
        "nan",
        "depth",
        "wrong_type",
        "missing_terminal",
        "oversized",
        "bad_uuid",
        "transcript_length",
        "metric",
        "meal",
        "flat_fraction",
        "nested_fraction",
    ],
)
async def test_voice_compromised_output_is_rejected(mutation):
    from app.services.voice_intent import ParsedIntent
    from parser_runner.algorithms import _data

    header = voice_header(UUID(int=1), Operation.voice_parse)
    head = dict(type="algorithm", kind="voice_parse", count=1, transcript_bytes=6)
    row = _data(ParsedIntent(kind="measurement", metric_type="weight", value=82))
    if mutation == "count":
        head["count"] = 16385
    elif mutation == "unknown":
        row["extra"] = True
    elif mutation == "nan":
        row["value"] = float("nan")
    elif mutation == "depth":
        row["journal_tags"] = [[[[[[[[["x"]]]]]]]]]
    elif mutation == "wrong_type":
        row["value"] = "82"
    elif mutation == "oversized":
        row["summary"] = "x" * 65537
    elif mutation == "bad_uuid":
        row["member_id"] = "foreign"
    elif mutation == "transcript_length":
        head["transcript_bytes"] = 5
    elif mutation == "metric":
        row["metric_type"] = "unknown_metric"
    elif mutation == "meal":
        row["meal"] = "unknown_meal"
    elif mutation == "flat_fraction":
        row["intake_fraction"] = 0.3
    elif mutation == "nested_fraction":
        row["intake_quantity"] = dict(fraction=0.3, amount=2, unit="mg", count=1)

    async def chunks():
        yield frame(metadata(head))
        yield frame(b"weight")
        yield frame(json.dumps(row).encode())
        if mutation != "missing_terminal":
            yield frame(metadata({"type": "success"}))

    with pytest.raises(ParserFailure):
        await read_result(FrameReader(chunks()), header)


@pytest.mark.parametrize("case", ["family", "mode", "locale"])
async def test_candidate_reservation_mismatch_before_execute(case):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.services.parser_algorithms import extract_candidates_isolated

    header = candidate_header(
        UUID(int=2) if case == "family" else UUID(int=1),
        mode="review" if case == "mode" else "extract",
        day_first=case != "locale",
    )
    active = SimpleNamespace(header=header, execute=AsyncMock())
    with pytest.raises(ParserFailure, match="invalid_request"):
        await extract_candidates_isolated("weight 82 kg", family_id=UUID(int=1), reservation=active)
    active.execute.assert_not_called()


@pytest.mark.parametrize(
    "operation", [Operation.candidates, Operation.voice_member, Operation.voice_parse]
)
async def test_algorithm_oversized_frame_rejected_before_body(operation):
    header = (
        candidate_header(UUID(int=1))
        if operation == Operation.candidates
        else voice_header(UUID(int=1), operation)
    )

    async def chunks():
        yield (65537).to_bytes(4, "big")
        pytest.fail("overlarge metadata body was requested")

    with pytest.raises(ParserFailure):
        await read_result(FrameReader(chunks()), header)


def test_second_reader_requires_model_part():
    with pytest.raises(ParserFailure, match="invalid_request"):
        candidate_header(UUID(int=1), mode="second_read")


@pytest.mark.parametrize(
    "operation", [Operation.candidates, Operation.voice_member, Operation.voice_parse]
)
@pytest.mark.parametrize("cancel", [False, True])
async def test_candidate_voice_broker_yields_refuses_busy_and_cleans_up(
    configured_parser_client, monkeypatch, operation, cancel
):
    import asyncio

    from app.services import parser_algorithms

    app = configured_parser_client.transport.app
    entered, release, unrelated = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = app.state.runtime.execute

    async def parked(*args, **kwargs):
        entered.set()
        await release.wait()
        async for chunk in original(*args, **kwargs):
            yield chunk

    monkeypatch.setattr(app.state.runtime, "execute", parked)

    async def invoke():
        if operation == Operation.candidates:
            return await parser_algorithms.extract_candidates_isolated(
                "Weight 82 kg", family_id=UUID(int=1)
            )
        if operation == Operation.voice_member:
            return await parser_algorithms.resolve_voice_member_isolated(
                "Weight 82 kg", [], family_id=UUID(int=1)
            )
        return await parser_algorithms.parse_voice_isolated(
            ("Weight 82 kg",),
            family_id=UUID(int=1),
            supplements=[],
            members=[],
            custom_metrics=[],
            now=datetime.datetime(2026, 10, 16, tzinfo=datetime.UTC),
            unit_system="metric",
            temperature_unit="C",
        )

    task = asyncio.create_task(invoke())
    try:
        async with asyncio.timeout(5):
            await entered.wait()
            asyncio.get_running_loop().call_soon(unrelated.set)
            await unrelated.wait()
            assert not task.done()
            with pytest.raises(ParserFailure, match="parser_busy"):
                await invoke()
            if cancel:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                release.set()
                await task
            assert app.state.scheduler.snapshot().active == 0
            assert not app.state.bindings
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
