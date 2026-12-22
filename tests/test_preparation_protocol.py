"""Preparation streams are atomic and bounded independently of document output."""

import io
import struct
from uuid import UUID

import pytest

from parser_runner import contract as c


def preparation_header(**kw):
    return c.JobHeader(
        family_id=UUID(int=1),
        operation=c.Operation.upload_prepare,
        part_count=2,
        limits=c.JobLimits(max_files=2),
        **kw,
    )


async def test_preparation_parts_and_binary_results_roundtrip():
    header = preparation_header()
    parts = (
        c.UploadPart(b"first", "text/plain", "one.txt"),
        c.UploadPart(b"second", "application/octet-stream", "two.bin"),
    )

    async def source():
        for chunk in c.encode_parts(header, parts):
            for offset in range(0, len(chunk), 3):
                yield chunk[offset : offset + 3]

    assert await c.read_parts(c.FrameReader(source()), header) == parts
    result = c.PreparationResult(
        (
            c.PreparedFile(0, None, "text/plain", b"first"),
            c.PreparedFile(1, "member.bin", "application/octet-stream", b"second"),
        ),
        2,
        11,
    )

    async def encoded():
        for chunk in c.encode_preparation(result, header):
            yield chunk

    staged = []
    assert (
        await c.read_result(
            c.FrameReader(encoded(), total_max=c.wire_limit(header)),
            header,
            staging_observer=staged.append,
        )
        == result
    )
    assert max(staged) == 11


@pytest.mark.parametrize(
    "case",
    ["late_failure", "missing_terminal", "wrong_counter", "trailing", "part_index", "file_limit"],
)
async def test_preparation_never_returns_partial_success(case):
    header = preparation_header()
    first = {
        "type": "file",
        "part_index": 0,
        "filename": "one.txt",
        "content_type": "text/plain",
        "size": 3,
    }
    if case == "part_index":
        first["part_index"] = 2
    if case == "file_limit":
        first["size"] = header.limits.output_file_bytes + 1
    raw = c.frame(c.metadata(first)) + c.frame(b"abc")
    if case == "late_failure":
        raw += c.frame(c.metadata({"type": "failure", "code": "invalid_archive"}))
    elif case != "missing_terminal":
        raw += c.frame(
            c.metadata(
                {
                    "type": "success",
                    "used_files": 1,
                    "used_bytes": 4 if case == "wrong_counter" else 3,
                }
            )
        )
    if case == "trailing":
        raw += c.frame(b"trailing")

    async def source():
        yield raw

    staged = []
    with pytest.raises(c.ParserFailure):
        await c.read_result(
            c.FrameReader(source(), total_max=c.wire_limit(header)),
            header,
            staging_observer=staged.append,
        )
    assert not staged or staged[-1] == 0


async def test_protection_worker_uses_fixed_operation():
    from app.services.sandbox_worker import run

    header = c.JobHeader(family_id=UUID(int=1), operation=c.Operation.protection_probe)

    async def request():
        yield c.frame(c.header_metadata(header))
        for chunk in c.encode_parts(
            header, (c.UploadPart(b"BP 128/82", "text/plain", "report.txt"),)
        ):
            yield chunk

    output = io.BytesIO()
    await run(request(), output)

    async def response():
        yield output.getvalue()

    assert await c.read_result(c.FrameReader(response()), header) == c.ProtectionResult(None, False)


async def test_preparation_wire_overflow_before_payload_read():
    header = preparation_header()
    read = []

    async def source():
        yield struct.pack(">I", c.META_MAX + 1)
        read.append(True)
        yield b"x"

    with pytest.raises(c.ParserFailure):
        await c.read_result(c.FrameReader(source(), total_max=c.wire_limit(header)), header)
    assert read == []


async def test_staging_charges_allocation_before_first_binary_frame():
    header = preparation_header()
    staged = []

    async def source():
        yield c.frame(
            c.metadata(
                {
                    "type": "file",
                    "part_index": 0,
                    "filename": None,
                    "content_type": "text/plain",
                    "size": 8,
                }
            )
        )
        assert staged == [8]
        yield c.frame(b"12345678")
        yield c.frame(c.metadata({"type": "success", "used_files": 1, "used_bytes": 8}))

    assert (
        await c.read_result(c.FrameReader(source()), header, staging_observer=staged.append)
    ).used_bytes == 8
    assert staged[-1] == 0


def test_preparation_policies_bind_aggregate_result_and_real_consumers():
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    rows = json.loads((root / "tests/snapshots/route-policy-review.json").read_text())["operations"]
    endpoints = {
        "app.api.documents.upload_document",
        "app.api.documents.upload_collection",
        "app.api.v1.documents.upload_document",
        "app.api.inbox_filing.file_inbox_item",
    }
    owned = [row for row in rows if row["endpoint"] in endpoints]
    assert len(owned) == 4
    for row in owned:
        assert "parser.preparation" in row["limiter_ids"]
        assert any(
            bound["requirement"] == "decoded-limit" and bound["maximum"] == 100 * c.MIB
            for bound in row["payload_bounds"]
        )
    broker = json.loads((root / "tests/snapshots/parser-runner-policy-review.json").read_text())[
        "operations"
    ]
    execute = next(row for row in broker if row["endpoint"] == "parser_runner.main.execute")
    assert max(bound["maximum"] for bound in execute["payload_bounds"]) == 113 * c.MIB


async def test_part_metadata_refused_before_source_bytes():
    header = preparation_header()
    reads = []

    async def source():
        yield c.frame(
            c.metadata(
                {
                    "type": "part",
                    "size": 3,
                    "content_type": "text/plain",
                    "name_hint": "source.txt",
                    "password": "p" * 1025,
                }
            )
        )
        reads.append(True)
        yield c.frame(b"abc")

    with pytest.raises(c.ParserFailure):
        await c.read_parts(c.FrameReader(source()), header)
    assert reads == []


@pytest.mark.parametrize(
    "endpoint",
    [
        "app.api.documents.upload_document",
        "app.api.documents.upload_collection",
        "app.api.v1.documents.upload_document",
        "app.api.inbox_filing.file_inbox_item",
    ],
)
def test_preparation_mixed_debt_requires_its_own_observation(endpoint):
    from pathlib import Path

    from app.config import get_settings
    from app.main import create_app
    from app.services.ratelimit import limiter_registry
    from scripts.generate_route_policy import inventory_app, load_baseline, load_debt, load_review
    from scripts.route_policy import enforcement_matches, validate_policies

    root = Path(__file__).resolve().parents[1] / "tests/snapshots"
    policies, _ = load_review(root / "route-policy-review.json")
    observations = [row for row in inventory_app(create_app()) if row.endpoint == endpoint]
    policy = policies[observations[0].key]
    registry = limiter_registry(get_settings())
    evidence = {}
    for control in policy.limiter_ids:
        for ref in registry[control].enforcement:
            if enforcement_matches(ref, observations[0], budget=True):
                evidence.setdefault(ref.regression_node, set()).add((control, policy.key))
    for bound in policy.payload_bounds:
        evidence.setdefault(bound.enforcement.regression_node, set()).add(
            (bound.requirement, policy.key)
        )
    for items in evidence.values():
        items.discard(("parser.preparation", policy.key))
    violations = validate_policies(
        observations,
        {policy.key: policy},
        budgets=registry,
        baseline=load_baseline(root / "route-policy-baseline.json"),
        debt=load_debt(root / "route-policy-legacy-debt.json"),
        admission_evidence=evidence,
    )
    missing = [v for v in violations if v.code == "missing_admission_observation"]
    assert len(missing) == 1
    assert "parser.preparation" in str(missing[0])


@pytest.mark.parametrize("case", ["oversize_declaration", "invalid_directory"])
def test_protection_detection_preserves_opaque_preview_without_decoding(case, monkeypatch):
    from app.services.zip_decode import probe_protection
    from tests.zip_fixtures import forge_declared_sizes, zip_bytes

    raw = zip_bytes({"report.txt": b"content"})
    raw = (
        forge_declared_sizes(raw, size=60 * c.MIB)
        if case == "oversize_declaration"
        else b"PKbroken"
    )
    # Preview detection does not admit an upload or allocate declared expanded output.
    assert probe_protection(raw, "application/zip", "opaque.zip") == c.ProtectionResult(
        "zip", False
    )


@pytest.mark.parametrize("kind", ["aes", "zipcrypto"])
def test_encrypted_zip_fixture_timestamps_are_fixed(kind):
    from tests.zip_fixtures import aes_zip, zipcrypto_zip

    raw = aes_zip() if kind == "aes" else zipcrypto_zip()[0]
    stamp = (12 << 11, ((2026 - 1980) << 9) | (10 << 5) | 16)
    assert struct.unpack_from("<HH", raw, 10) == stamp
    central = raw.index(b"PK\x01\x02")
    assert struct.unpack_from("<HH", raw, central + 12) == stamp
