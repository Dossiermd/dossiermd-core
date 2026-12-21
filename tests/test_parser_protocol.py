"""Boundaries are checked before payload reads, decoding or retention."""

import struct
from uuid import UUID

import httpx
import pytest

from tests.parser_runner_helpers import ScriptedTransport, header_bytes


async def test_oversized_frame_refused_before_payload_read():
    from parser_runner.contract import FrameReader, ParserFailure

    reads = []

    async def chunks():
        yield struct.pack(">I", 1024 * 1024 + 1)
        reads.append("payload")
        yield b"x"

    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        await FrameReader(chunks()).read_frame(maximum=1024 * 1024)
    assert reads == []


@pytest.mark.parametrize(
    "changes",
    [
        {"operation": op}
        for op in (
            "shell",
            "../../extract",
            "https://host/file",
        )
    ]
    + [{key: "untrusted"} for key in ("executable", "image", "path", "url", "PYTHONPATH")]
    + [{"version": True}, {"part_count": True}, {"family_id": "no"}, {"max_pages": 9}],
)
def test_closed_header(changes):
    from parser_runner.contract import ParserFailure, decode_header

    with pytest.raises(ParserFailure, match="invalid_request"):
        decode_header(header_bytes(**changes))


@pytest.mark.parametrize(
    "raw",
    [b'{"version":1,"version":1}', b'{"x":NaN}', b"[" * 9 + b"]" * 9, b"\xff", b"x" * 65537],
    ids=["duplicate", "nan", "depth", "utf8", "size"],
)
def test_metadata_is_bounded_and_strict(raw):
    from parser_runner.contract import ParserFailure, decode_header

    with pytest.raises(ParserFailure):
        decode_header(raw)


async def test_fragmentation_and_truncation():
    from parser_runner.contract import FrameReader, ParserFailure

    async def chunks():
        for byte in struct.pack(">I", 3) + "£x".encode() + struct.pack(">I", 2) + b"x":
            yield bytes([byte])

    reader = FrameReader(chunks())
    assert await reader.read_frame(maximum=3) == "£x".encode()
    with pytest.raises(ParserFailure, match="invalid_request"):
        await reader.read_frame(maximum=3)


async def test_result_coverage_and_binary_pages():
    from app.services.parser_client import ParserClient
    from parser_runner.contract import (
        ExtractionCoverage,
        JobHeader,
        ParsedDocument,
        UploadPart,
        encode_result,
    )

    coverage = ExtractionCoverage(
        method="ocr", pages_total=12, pages_read=10, completeness="partial"
    )
    transport = ScriptedTransport(
        result=b"".join(
            encode_result(ParsedDocument("Exact £ report", (b"\x89PNG\r\n\x1a\n",), coverage))
        )
    )
    client = ParserClient("http://127.0.0.1", "t" * 32, transport=transport, allow_loopback=True)
    async with client.reserve(JobHeader(family_id=UUID(int=1), want_pages=True)) as reservation:
        result = await reservation.execute((UploadPart(b"x", "text/plain", "source.txt"),))
        assert result == ParsedDocument("Exact £ report", (b"\x89PNG\r\n\x1a\n",), coverage)
    assert transport.job_ids == [transport.job_id, transport.job_id]


@pytest.mark.parametrize("case", ["truncated", "trailing", "invalid_coverage", "overflow"])
async def test_malformed_results_never_return_partial_success(case):
    from app.services.parser_client import ParserClient
    from parser_runner.contract import (
        JobHeader,
        ParsedDocument,
        ParserFailure,
        UploadPart,
        encode_result,
        frame,
        metadata,
    )

    result = b"".join(encode_result(ParsedDocument("report")))
    if case == "truncated":
        result = result[:-1]
    if case == "trailing":
        result += frame(b"junk")
    if case == "invalid_coverage":
        result = frame(
            metadata(
                {"type": "document", "text_bytes": 0, "pages": [], "coverage": {"pages_read": -1}}
            )
        )
    if case == "overflow":
        result = struct.pack(">I", 16 * 1024**2 + 1)
    client = ParserClient(
        "http://127.0.0.1",
        "t" * 32,
        transport=ScriptedTransport(result=result),
        allow_loopback=True,
    )
    with pytest.raises(ParserFailure):
        async with client.reserve(JobHeader(family_id=UUID(int=1), want_pages=True)) as reservation:
            await reservation.execute((UploadPart(b"x", "text/plain", "source.txt"),))


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pass@10.0.0.1",
        "https://10.0.0.1/path",
        "https://10.0.0.1/?q=x",
        "https://[fd00:ec2::254]",  # EC2 IPv6 metadata, inside fc00::/7
        "https://169.254.169.254",
        "http://10.0.0.1",
        "https://127.0.0.1",
        "https://8.8.8.8",
    ],
)
async def test_private_origin_rejects_unsafe_targets(url):
    from app.services.net_guard import resolve_private_service_url

    with pytest.raises(ValueError):
        await resolve_private_service_url(url)


async def test_pinned_private_transport_keeps_tls_hostname(monkeypatch):
    from app.services.parser_client import PinnedBackend

    attempts = []

    class Backend:
        async def connect_tcp(self, host, port, **kw):
            attempts.append(host)
            return object()

    backend = PinnedBackend(("10.2.3.4",), Backend())
    await backend.connect_tcp("runner.private", 443)
    assert attempts == ["10.2.3.4"]


def test_text_sink_checks_before_retaining_next_write():
    from parser_runner.contract import TextSink

    sink = TextSink(4)
    assert sink.write("££") == 2
    sink.write("x" * 100)
    assert sink.getvalue() == "££"
    assert sink.retained_bytes == 4 and sink.truncated


def test_truncated_text_sink_stops_retaining_subsequent_writes():
    from parser_runner.contract import TextSink

    sink = TextSink(4)
    sink.write("££x")
    entries = len(sink._pieces)
    allocated = sink._pieces.__sizeof__()
    for _ in range(100_000):
        assert sink.write("ignored") == 7
    assert sink.getvalue() == "££"
    assert sink.retained_bytes == 4
    assert len(sink._pieces) == entries
    assert sink._pieces.__sizeof__() == allocated


@pytest.mark.parametrize("code", ["invalid_request", "input_limit_exceeded"])
def test_content_refusals_use_spec_copy(code):
    from parser_runner.contract import ParserFailure

    assert ParserFailure(code).detail == {
        "code": code,
        "message": "We could not read this file safely. Try a supported format or a smaller file.",
    }


def test_plain_text_output_is_bounded_before_coverage_success():
    from app.services.extract import extract_with_coverage

    text, coverage = extract_with_coverage("text/plain", "x.txt", b"a" * (4 * 1024**2 + 1))
    assert len(text.encode()) == 4 * 1024**2
    assert coverage["text_truncated"] and coverage["completeness"] == "partial"


def test_binary_sink_refuses_before_retaining_overflow():
    from parser_runner.contract import BinarySink, ParserFailure

    sink = BinarySink(4)
    sink.write(b"abcd")
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        sink.write(b"e")
    assert sink.getvalue() == b"abcd"


async def test_malformed_broker_protocol_is_sanitized_infrastructure_failure():
    from app.services.parser_client import ParserClient
    from parser_runner.contract import JobHeader, ParserCode, ParserFailure, UploadPart

    client = ParserClient(
        "http://127.0.0.1",
        "t" * 32,
        transport=ScriptedTransport(result=b"not a frame"),
        allow_loopback=True,
    )
    with pytest.raises(ParserFailure) as failure:
        async with client.reserve(JobHeader(family_id=UUID(int=1))) as r:
            await r.execute((UploadPart(b"x", "text/plain", "source.txt"),))
    assert failure.value.code == ParserCode.parser_unavailable


def test_replacement_utf8_spends_the_output_budget_before_coverage():
    from app.services.extract import extract_with_coverage

    text, coverage = extract_with_coverage(
        "text/plain", "source.txt", b"\xff" * (4 * 1024**2 // 3 + 1)
    )
    assert len(text.encode()) <= 4 * 1024**2
    assert coverage["text_truncated"] and coverage["completeness"] == "partial"


async def test_private_dns_is_pinned_without_a_second_resolution(monkeypatch):
    import asyncio
    import socket

    from app.services.net_guard import resolve_private_service_url, resolve_public_url
    from app.services.parser_client import PinnedBackend

    queries, connections = [], []

    async def resolve(*args, **kwargs):
        queries.append(args[0])
        address = "10.2.3.4" if len(queries) == 1 else "169.254.169.254"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    addresses = await resolve_private_service_url("https://runner.private")

    class Backend:
        async def connect_tcp(self, host, port, **kwargs):
            connections.append(host)
            return object()

    backend = PinnedBackend(addresses, Backend())
    await backend.connect_tcp("runner.private", 443)
    await backend.connect_tcp("runner.private", 443)
    assert queries == ["runner.private"] and connections == ["10.2.3.4", "10.2.3.4"]
    with pytest.raises(ValueError):
        await resolve_public_url("https://runner.private")


async def test_redirect_cannot_move_job_credentials_or_body():
    from app.services.parser_client import ParserClient
    from parser_runner.contract import JobHeader, ParserFailure

    requests = []

    class Redirect(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            requests.append(request.url.host)
            return httpx.Response(307, headers={"Location": "https://169.254.169.254/secret"})

    client = ParserClient("https://runner.private", "t" * 32, transport=Redirect())
    with pytest.raises(ParserFailure, match="parser_unavailable"):
        async with client.reserve(JobHeader(family_id=UUID(int=1))):
            pass
    assert requests == ["runner.private"]


async def test_certificate_failure_keeps_the_configured_tls_hostname():
    import httpcore

    from app.services.parser_client import ParserClient, PinnedBackend
    from parser_runner.contract import JobHeader, ParserFailure

    names = []

    class Stream:
        async def start_tls(self, ssl_context, server_hostname, timeout):
            names.append(server_hostname)
            assert ssl_context.check_hostname
            raise httpcore.ConnectError("synthetic certificate mismatch")

        async def aclose(self):
            pass

    class Backend:
        async def connect_tcp(self, host, port, **kwargs):
            assert host == "10.2.3.4"
            return Stream()

    transport = httpx.AsyncHTTPTransport(trust_env=False)
    transport._pool = httpcore.AsyncConnectionPool(
        network_backend=PinnedBackend(("10.2.3.4",), Backend())
    )
    client = ParserClient("https://runner.private", "t" * 32, transport=transport)
    with pytest.raises(ParserFailure, match="parser_unavailable"):
        async with client.reserve(JobHeader(family_id=UUID(int=1))):
            pass
    assert names == ["runner.private"]


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "mutation",
    [
        "count",
        "unknown",
        "nan",
        "nested",
        "wrong_type",
        "missing_terminal",
        "bad_point",
        "oversized_point",
    ],
)
async def test_algorithm_route_result_rejects_compromised_child(mutation):
    import json

    from parser_runner.contract import (
        FrameReader,
        JobHeader,
        Operation,
        ParserFailure,
        frame,
        metadata,
        read_result,
    )

    route = {
        "activity_type": "running",
        "title": "Synthetic route",
        "performed_on": "2024-01-01",
        "started_at": None,
        "ended_at": None,
    }
    count, point = 1, b'{"lat":51.5,"lng":-0.1}'
    if mutation == "count":
        count = 100_001
    if mutation == "unknown":
        route["source"] = "unexpected"
    if mutation == "nan":
        point = b'{"lat":NaN,"lng":0}'
    if mutation == "nested":
        point = b'{"lat":' + b"[" * 9 + b"0" + b"]" * 9 + b',"lng":0}'
    if mutation == "wrong_type":
        point = b'{"lat":"51.5","lng":0}'
    if mutation == "bad_point":
        point = b'{"lat":999,"lng":0}'
    if mutation == "oversized_point":
        point = json.dumps({"lat": 0, "lng": 0, "x": "a" * 1024}).encode()

    async def source():
        yield frame(metadata({"type": "route", "count": count, "route": route}))
        yield frame(point)
        if mutation != "missing_terminal":
            yield frame(metadata({"type": "success"}))

    with pytest.raises(ParserFailure):
        await read_result(
            FrameReader(source()),
            JobHeader(family_id=UUID(int=1), operation=Operation.route_import),
        )


@pytest.mark.security_foundation
async def test_algorithm_route_worker_roundtrip():
    import io

    from app.services.sandbox_worker import run
    from parser_runner.contract import (
        FrameReader,
        JobHeader,
        Operation,
        UploadPart,
        encode_parts,
        frame,
        header_metadata,
        read_result,
    )
    from tests.test_workout_route import _GPX

    header = JobHeader(family_id=UUID(int=1), operation=Operation.route_import)

    async def source():
        yield frame(header_metadata(header))
        for part in encode_parts(header, (UploadPart(_GPX, "application/octet-stream", "opaque"),)):
            yield part

    out = io.BytesIO()
    await run(source(), out)

    async def result():
        yield out.getvalue()

    parsed = await read_result(FrameReader(result()), header)
    assert parsed["title"] == "Morning Run" and len(parsed["points"]) == 3


@pytest.mark.security_foundation
def test_algorithm_route_encoder_refuses_before_first_over_budget_frame():
    from parser_runner.algorithms import encode_route
    from parser_runner.contract import JobHeader, JobLimits, Operation, ParserFailure

    header = JobHeader(
        family_id=UUID(int=1), operation=Operation.route_import, limits=JobLimits(result_bytes=1)
    )
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        next(encode_route(None, header))


@pytest.mark.security_foundation
@pytest.mark.parametrize("doctype", [False, True])
@pytest.mark.parametrize("zipped", [False, True])
async def test_algorithm_health_worker_roundtrip(doctype, zipped):
    import io
    from dataclasses import asdict
    from uuid import UUID

    from app.services.health_import import parse_health
    from app.services.sandbox_worker import run
    from parser_runner.contract import (
        FrameReader,
        JobHeader,
        Operation,
        UploadPart,
        encode_parts,
        frame,
        header_metadata,
        read_result,
    )
    from tests.test_health_import import APPLE_XML, APPLE_XML_WITH_DOCTYPE
    from tests.zip_fixtures import zip_bytes

    data = APPLE_XML_WITH_DOCTYPE if doctype else APPLE_XML
    if zipped:
        data = zip_bytes({"export.xml": data})
    header = JobHeader(
        family_id=UUID(int=1), operation=Operation.health_import, algorithm_options={"format": None}
    )

    async def source():
        yield frame(header_metadata(header))
        for chunk in encode_parts(
            header, (UploadPart(data, "application/octet-stream", "health"),)
        ):
            yield chunk

    output = io.BytesIO()
    await run(source(), output)

    async def result():
        yield output.getvalue()

    parsed = await read_result(FrameReader(result()), header)
    assert asdict(parsed) == asdict(parse_health(APPLE_XML))


@pytest.mark.security_foundation
@pytest.mark.parametrize("member_limit", [1, 2, 200])
async def test_algorithm_health_runtime_fixture_reaches_mixed_sample_ceiling(
    monkeypatch, member_limit
):
    from collections import Counter
    from uuid import UUID

    from app.config import get_settings
    from parser_runner.contract import FrameReader, ParserFailure, read_result
    from tests.health_fixtures import health_sample_ceiling_job
    from tests.parser_runner_helpers import LocalContractRuntime

    monkeypatch.setattr(get_settings(), "max_zip_files", member_limit)
    header, parts = health_sample_ceiling_job("health_fitbit_mixed")
    reader = FrameReader(LocalContractRuntime().execute(header, parts, job_id=UUID(int=1)))
    if member_limit == 1:
        with pytest.raises(ParserFailure, match="input_limit_exceeded"):
            await read_result(reader, header)
    else:
        parsed = await read_result(reader, header)
        assert Counter(s.metric_type.value for s in parsed.samples) == {
            "weight": 5000,
            "bmi": 5000,
            "steps": 10000,
        }
        assert parsed.parse_limit_reached
        assert (
            "Additional input was not counted; split the file to import the rest." in parsed.errors
        )


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "case",
    [
        "count",
        "combined_count",
        "unknown",
        "nested",
        "nan",
        "wrong_type",
        "missing_terminal",
        "oversized",
        "wrong_kind",
    ],
)
async def test_algorithm_health_result_rejects_compromised_child(case):
    import json
    from uuid import UUID

    from parser_runner.algorithms import read_health
    from parser_runner.contract import (
        FrameReader,
        JobHeader,
        Operation,
        ParserFailure,
        frame,
        metadata,
    )

    head = {
        "type": "algorithm",
        "kind": "health_import",
        "samples": 1,
        "errors": 0,
        "guess": {"format": "csv", "detection": "unknown"},
        "parse_limit_reached": False,
        "issues": [],
    }
    sample = {
        "metric_type": "weight",
        "value": 80,
        "value2": None,
        "unit": "kg",
        "measured_at": "2026-10-16T12:00:00Z",
        "custom_metric": None,
        "notes": None,
    }
    if case == "count":
        head["samples"] = 20001
    if case == "combined_count":
        head.update(samples=20000, errors=20000)
    if case == "unknown":
        sample["secret"] = 1
    if case == "nested":
        sample["notes"] = [0] * 30000
    if case == "nan":
        sample["value"] = float("inf")
    if case == "wrong_type":
        sample["value"] = True
    if case == "wrong_kind":
        head["kind"] = "route_import"

    async def source():
        yield frame(metadata(head))
        if case in ("count", "combined_count"):
            raise AssertionError("over-budget count read a sample")
        if case == "oversized":
            yield (1024**2 + 1).to_bytes(4, "big")
            raise AssertionError("oversized payload read")
        yield frame(json.dumps(sample).encode())
        if case != "missing_terminal":
            yield frame(metadata({"type": "success"}))

    with pytest.raises(ParserFailure):
        await read_health(
            FrameReader(source()),
            JobHeader(family_id=UUID(int=1), operation=Operation.health_import),
        )


@pytest.mark.security_foundation
async def test_algorithm_health_string_admission_precedes_json_expansion(monkeypatch):
    import json

    from parser_runner.algorithms import _decode_health_sample
    from parser_runner.contract import ParserFailure

    payload = json.dumps(
        {
            "metric_type": "weight",
            "value": 80,
            "value2": None,
            "unit": "kg",
            "measured_at": "2026-10-16T12:00:00Z",
            "custom_metric": None,
            "notes": "x" * 65537,
        }
    ).encode()

    def forbidden(*args, **kwargs):
        raise AssertionError("over-budget string expanded in parent")

    monkeypatch.setattr(json, "loads", forbidden)
    with pytest.raises(ParserFailure):
        _decode_health_sample(payload)


@pytest.mark.security_foundation
@pytest.mark.parametrize("field", ["notes", "unit", "custom_metric", "message"])
async def test_algorithm_health_invalid_unicode_has_sanitized_failure(field):
    import json

    from parser_runner.algorithms import _decode_health_object, _decode_health_sample
    from parser_runner.contract import ParserFailure

    value = "SYNTHETIC_SENTINEL\ud800"
    sample = {
        "metric_type": "weight",
        "value": 80,
        "value2": None,
        "unit": "kg",
        "measured_at": "2026-10-16T12:00:00Z",
        "custom_metric": None,
        "notes": None,
    }
    sample[field] = value
    payload = json.dumps({"message": value} if field == "message" else sample).encode()
    with pytest.raises(ParserFailure) as caught:
        if field == "message":
            _decode_health_object(payload, {"message"}, 1024)
        else:
            _decode_health_sample(payload)
    assert "SYNTHETIC_SENTINEL" not in str(caught.value.args)


@pytest.mark.security_foundation
async def test_algorithm_health_midstream_limit_failure_remains_typed():
    from uuid import UUID

    from parser_runner.algorithms import read_health
    from parser_runner.contract import (
        FrameReader,
        JobHeader,
        Operation,
        ParserFailure,
        frame,
        metadata,
    )

    async def source():
        yield frame(
            metadata(
                {
                    "type": "algorithm",
                    "kind": "health_import",
                    "samples": 1,
                    "errors": 0,
                    "guess": {"format": "csv", "detection": "unknown"},
                    "parse_limit_reached": False,
                    "issues": [],
                }
            )
        )
        yield frame(metadata({"type": "failure", "code": "input_limit_exceeded"}))

    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        await read_health(
            FrameReader(source()),
            JobHeader(family_id=UUID(int=1), operation=Operation.health_import),
        )


@pytest.mark.security_foundation
async def test_algorithm_health_preserves_admitted_fractional_offset_timestamps():
    from uuid import UUID

    from app.services.health_import import parse_health
    from parser_runner.algorithms import encode_health, read_health
    from parser_runner.contract import FrameReader, JobHeader, Operation

    data = b"metric,value,date\nweight,80,2026-10-16T12:00:00.123456+05:45:30.123456\n"
    expected = parse_health(data, format="csv")
    header = JobHeader(family_id=UUID(int=1), operation=Operation.health_import)
    wire = b"".join(encode_health(expected, header))

    async def source():
        yield wire

    assert await read_health(FrameReader(source()), header) == expected


@pytest.mark.security_foundation
async def test_health_issues_survive_fragmented_algorithm_frames():
    from app.services.health_import import parse_health
    from parser_runner.algorithms import encode_health, read_health
    from parser_runner.contract import FrameReader, JobHeader, Operation
    from tests.import_issue_fixtures import ROW_8_CSV

    header = JobHeader(
        family_id=UUID(int=1),
        operation=Operation.health_import,
        algorithm_options={"format": "csv"},
    )
    expected = parse_health(ROW_8_CSV, format="csv")
    assert len(expected.samples) == 6
    assert len(expected.issues) == 1 and expected.issues[0].row == 8

    async def chunks():
        for byte in b"".join(encode_health(expected, header)):
            yield bytes([byte])

    assert await read_health(FrameReader(chunks()), header) == expected


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "null",
        "non_list",
        "26",
        "unknown",
        "duplicate",
        "utf8",
        "depth",
        "long_value",
        "long_column",
        "long_code",
        "array_bytes",
        "nested_decoy",
        "escaped_duplicate",
        "result_bytes",
        "frame_bytes",
        "wrong_operation",
        "trailing",
        "truncated",
        "missing_terminal",
    ],
)
async def test_health_issue_result_refusal_is_atomic(case, monkeypatch):
    import json

    from parser_runner import algorithms
    from parser_runner.contract import FrameReader, JobHeader, Operation, ParserFailure, frame

    row = b'{"row":8,"column":"Value","code":"not_number","value":"abc"}'
    issues = b"[" + row + b"]"
    if case == "null":
        issues = b"null"
    if case == "non_list":
        issues = b"{}"
    if case == "26":
        issues = b"[" + b",".join([row] * 26) + b"]"
    if case == "unknown":
        issues = issues.replace(b'"row":8', b'"exception":"PHI_SENTINEL","row":8')
    if case == "duplicate":
        issues = issues.replace(b'"row":8', b'"row":7,"row":8')
    if case == "utf8":
        issues = issues.replace(b"abc", b"\xff")
    if case == "depth":
        issues = b"[" * 9 + b"0" + b"]" * 9
    if case == "long_value":
        issues = issues.replace(b"abc", b"x" * 81)
    if case == "long_column":
        issues = issues.replace(b"Value", b"x" * 81)
    if case == "long_code":
        issues = issues.replace(b"not_number", b"x" * 81)
    if case == "array_bytes":
        issues = b"[" + b" " * 16384 + row + b"]"
    head = (
        b'{"type":"algorithm","kind":"health_import","samples":0,"errors":0,'
        b'"guess":{"format":"csv","detection":"unknown"},"parse_limit_reached":false'
    )
    head += (b"" if case == "missing" else b',"issues":' + issues) + b"}"
    if case == "nested_decoy":
        head = head.replace(b'"detection":"unknown"', b'"detection":"unknown","issues":[]')
        head = head.replace(
            b',"issues":' + issues, b',"\\u0069ssues":[' + b"null," * 4000 + b"null]"
        )
    if case == "escaped_duplicate":
        head = head[:-1] + b',"\\u0069ssues":[' + b"null," * 4000 + b"null]}"
    header = JobHeader(
        family_id=UUID(int=1),
        operation=(
            Operation.route_import if case == "wrong_operation" else Operation.health_import
        ),
    )
    suffix = frame(b'{"type":"success"}')
    if case == "trailing":
        suffix += b"trailing"
    if case == "truncated":
        suffix = suffix[:-1]
    if case == "missing_terminal":
        suffix = b""
    if case == "result_bytes":
        # Individually admitted samples still cannot exceed the whole-result cap.
        head = head.replace(b'"samples":0', b'"samples":300')
        sample = json.dumps(
            {
                "metric_type": "weight",
                "value": 70,
                "value2": None,
                "unit": "kg",
                "measured_at": "2026-10-16T12:00:00Z",
                "custom_metric": None,
                "notes": "x" * 65536,
            }
        ).encode()
        suffix = frame(sample) * 300 + suffix
    if case == "frame_bytes":
        head = head.replace(b'"samples":0', b'"samples":1')
        suffix = (1024**2 + 1).to_bytes(4, "big")

    def forbidden(*args, **kwargs):
        pytest.fail("unadmitted issue array expanded or constructed")

    monkeypatch.setattr(algorithms, "ParsedImportIssue", forbidden)
    if case in {
        "26",
        "unknown",
        "duplicate",
        "utf8",
        "depth",
        "long_value",
        "long_column",
        "long_code",
        "array_bytes",
        "nested_decoy",
        "escaped_duplicate",
    }:
        monkeypatch.setattr(json, "loads", forbidden)

    async def chunks():
        yield frame(head)
        yield suffix

    with pytest.raises(ParserFailure):
        await algorithms.read_health(FrameReader(chunks()), header)


@pytest.mark.security_foundation
async def test_health_issue_worker_collects_before_returning_frames():
    import io

    from app.services.sandbox_worker import run
    from parser_runner.algorithms import read_health
    from parser_runner.contract import (
        FrameReader,
        JobHeader,
        Operation,
        UploadPart,
        encode_parts,
        frame,
        header_metadata,
    )
    from tests.import_issue_fixtures import ROW_8_CSV

    header = JobHeader(
        family_id=UUID(int=1),
        operation=Operation.health_import,
        algorithm_options={"format": "csv"},
    )

    async def request():
        yield frame(header_metadata(header))
        for part in encode_parts(header, (UploadPart(ROW_8_CSV, "text/csv", "opaque"),)):
            yield part

    output = io.BytesIO()
    await run(request(), output)

    async def response():
        yield output.getvalue()

    result = await read_health(FrameReader(response()), header)
    assert len(result.samples) == 6 and len(result.issues) == 1
    assert result.issues[0].row == 8 and result.issues[0].value == "abc"
    assert result.errors == ("Row 8: 'abc' isn't a number.",)


async def test_plain_http_reaches_only_a_private_sidecar(monkeypatch):
    """A self-hosted parser is a sidecar on an internal Compose network, reached over HTTP
    (ADR-0068); the opt-in still refuses public, metadata and loopback addresses."""
    import asyncio
    import socket

    from app.services.net_guard import resolve_private_service_url

    async def resolve(host, *args, **kwargs):
        address = {"parser-runner": "172.19.0.2", "public": "8.8.8.8"}[host]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 8004))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    assert await resolve_private_service_url("http://parser-runner:8004", allow_http=True) == (
        "172.19.0.2",
    )
    with pytest.raises(ValueError):
        await resolve_private_service_url("http://parser-runner:8004")
    for url in ("http://public:8004", "http://169.254.169.254", "http://127.0.0.1"):
        with pytest.raises(ValueError):
            await resolve_private_service_url(url, allow_http=True)


def test_only_a_self_hosted_server_lets_the_parser_client_use_http(monkeypatch):
    from app.config import get_settings
    from app.services.parser_client import get_parser_client

    settings = get_settings()
    monkeypatch.setattr(settings, "parser_sandbox", True)
    monkeypatch.setattr(settings, "deployment_kind", "self_hosted")
    assert get_parser_client().allow_http is True
    monkeypatch.setattr(settings, "deployment_kind", "hosted")
    assert get_parser_client().allow_http is False
