"""Regressions for nested/prefixed ZIPs and bounded message-container parsing."""

from __future__ import annotations

import io
import struct
import threading
import time
import zipfile
from email.message import EmailMessage

import pytest
from sqlalchemy import select

import app.db as _db
from app.config import get_settings
from app.models.document import Document, DocumentCollection
from app.models.inbound_mail import InboundStatus
from app.services.inbound_mail import filing, type_policy
from app.services.inbound_mail.split_sandbox import split_isolated
from parser_runner.contract import PreparationResult, PreparedFile
from tests.inbound_mail_helpers import (
    auth,
    deliver,
    drain,
    only_item,
    patch_trust,
    setup_account,
    summary_of,
    trust,
)
from tests.test_inbound_hardening import SENDER, _configured_scanner, _mail, _zip
from tests.test_inbound_verdicts_and_containers import MIB, _declared_zip
from tests.test_inbox_filing import _file, _ready


def _padded_zip(*, active: bool) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("padding.txt", b"x" * 6000)
        archive.writestr("launch.js" if active else "report.pdf", b"synthetic")
    data = buf.getvalue()
    assert data.find(b"PK\x01\x02") > 4096
    return data


def _nested_zip(data: bytes) -> bytes:
    msg = EmailMessage()
    msg.set_content("Synthetic forward")
    msg.add_attachment(data, maintype="application", subtype="zip", filename="reports.zip")
    return msg.as_bytes()


def _repeated_header(parameters: int) -> bytes:
    return (
        b"Content-Type: application/octet-stream\nContent-Disposition: attachment"
        + b"; a=b" * parameters
        + b"\n\nsynthetic"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("include_data", [False, True])
@pytest.mark.parametrize("active", [False, True])
async def test_container_inspects_zip_directory_beyond_magic_prefix(
    monkeypatch, sandbox, include_data, active
):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    raw = _mail("forward.eml", _nested_zip(_padded_zip(active=active)))
    [part] = (await split_isolated(raw, include_data=include_data)).parts
    assert (part.kind, part.drop_reason) == (
        ("dropped", "blocked_container") if active else ("attachment", None)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_nested_script_zip_cannot_be_filed(client, monkeypatch, sandbox):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    raw = _mail("forward.eml", _nested_zip(_padded_zip(active=True)))
    ctx, row = await _ready(client, monkeypatch, "nested-zip-policy@example.com", raw)
    response = await _file(client, ctx, row, parts=[{"part_id": "2", "include": True}])
    assert response.status_code == 422
    async with _db.SessionLocal() as session:
        assert await session.scalar(select(Document.id)) is None
        assert await session.scalar(select(DocumentCollection.id)) is None


def test_nested_zip_decode_cannot_exceed_scan_file_budget(monkeypatch):
    # Use a small budget to exercise the exact branch without a 50 MiB test fixture.
    monkeypatch.setattr(type_policy, "SCAN_MAX_FILE_BYTES", 512, raising=False)
    assert type_policy.blocked_container(_nested_zip(_padded_zip(active=False)))


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_undecodable_nested_zip_is_quarantined(monkeypatch, sandbox):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    nested = (
        b"Content-Type: application/zip\n"
        b"Content-Disposition: attachment; filename=reports.zip\n"
        b"Content-Transfer-Encoding: base64\n\n!not-base64!"
    )
    [part] = (await split_isolated(_mail("forward.eml", nested), include_data=False)).parts
    assert (part.kind, part.drop_reason) == ("dropped", "blocked_container")


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_real_over_budget_nested_zip_is_quarantined(monkeypatch, sandbox):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("padding.txt", b"x" * (50 * MIB + 1))
    # Binary transfer keeps this fixture close to the decoded budget. The outer
    # .eml attachment still traverses the actual child/thread split entry point.
    nested = (
        b"Content-Type: application/zip\n"
        b"Content-Disposition: attachment; filename=reports.zip\n"
        b"Content-Transfer-Encoding: binary\n\n" + buf.getvalue()
    )
    [part] = (await split_isolated(_mail("forward.eml", nested), include_data=False)).parts
    assert (part.kind, part.drop_reason) == ("dropped", "blocked_container")


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("preamble", [b"Harmless preamble\n", b"%PDF-1.7\nsynthetic PDF\n%%EOF\n"])
async def test_prefixed_and_polyglot_script_zips_are_blocked(monkeypatch, sandbox, preamble):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (
        await split_isolated(_mail("report.pdf", preamble + _zip("launch.js")), include_data=False)
    ).parts
    assert (part.kind, part.drop_reason) == ("dropped", "blocked_type")


@pytest.mark.parametrize("kind", ["pdf", "docx", "dicom"])
def test_passive_clinical_formats_remain_allowed(kind):
    data = {
        "pdf": b"%PDF-1.7\nsynthetic\n%%EOF\n",
        "docx": _zip("[Content_Types].xml", "word/document.xml"),
        "dicom": b"\x00" * 128 + b"DICM" + b"synthetic",
    }[kind]
    assert not type_policy.blocked_type(f"report.{kind}", "application/octet-stream", data)


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("configured", [False, True])
async def test_prefixed_oversize_zip_processing_is_inconclusive_only_with_scanner(
    client, monkeypatch, sandbox, configured
):
    ctx = await setup_account(client, monkeypatch, "prefixed-size-policy@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    _configured_scanner(monkeypatch, "stream: OK\x00")
    if not configured:
        monkeypatch.setattr(get_settings(), "clamav_host", "")
    data = b"Harmless preamble\n" + _declared_zip([60 * MIB])
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.infolist()[0].file_size == 60 * MIB
    await deliver(_mail("reports.zip", data), ctx.address)
    await drain()
    row = await only_item(ctx.user_id)
    if not sandbox:
        from tests.inbound_mail_helpers import payload_of

        assert row.status == InboundStatus.processing
        raw, summary = await payload_of(row.id)
        assert raw is not None and summary is None
        return  # Disabled extraction is retryable failure, never successful empty text.
    assert row.status == InboundStatus.ready
    [part] = (await summary_of(row.id)).parts
    assert (part.kind, part.drop_reason, part.infected) == (
        ("dropped", "unscanned", False) if configured else ("attachment", None, False)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["preview", "filing"])
async def test_prefixed_private_oversize_zip_is_refused_before_unpack(client, monkeypatch, surface):
    msg = EmailMessage()
    msg["From"] = SENDER
    msg["Subject"] = "#private"
    msg.set_content("Synthetic body")
    msg.add_attachment(
        b"Harmless preamble\n" + _declared_zip([60 * MIB]),
        maintype="application",
        subtype="zip",
        filename="reports.zip",
    )
    ctx, row = await _ready(
        client, monkeypatch, "prefixed-private-policy@example.com", msg.as_bytes()
    )
    _configured_scanner(monkeypatch, "stream: OK\x00")

    async def never_prepare(*args, **kwargs):
        raise AssertionError("size refusal must happen before unpacking")

    monkeypatch.setattr(filing, "prepare_upload_isolated", never_prepare)
    response = (
        await client.get(f"/families/{ctx.unit_id}/inbox/{row.id}/parts/2", headers=auth(ctx.token))
        if surface == "preview"
        else await _file(client, ctx, row)
    )
    assert response.status_code == 503
    assert response.json()["detail"] == "malware_scanner_unavailable"
    async with _db.SessionLocal() as session:
        assert await session.scalar(select(Document.id)) is None
        assert await session.scalar(select(DocumentCollection.id)) is None


def test_malformed_directory_is_unvouched_but_not_a_type_block():
    data = bytearray(b"Harmless preamble\n" + _zip("safe.txt"))
    end = data.rfind(b"PK\x05\x06")
    # The resolver requires a directory signature at the computed start; this +1 size loses it.
    size = struct.unpack_from("<I", data, end + 12)[0]
    struct.pack_into("<I", data, end + 12, size + 1)
    assert not type_policy.blocked_type("reports.zip", "application/zip", bytes(data))
    assert not type_policy.zip_exceeds_scan_limits(bytes(data), 50 * MIB, 100 * MIB)
    assert not type_policy.blocked_container(_nested_zip(bytes(data)))


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_repeated_parameter_header_is_bounded_in_both_modes(monkeypatch, sandbox):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    start = time.monotonic()
    [part] = (
        await split_isolated(_mail("forward.eml", _repeated_header(13_107)), include_data=False)
    ).parts
    assert (part.kind, part.drop_reason) == ("dropped", "blocked_container")
    assert time.monotonic() - start < 10


def test_adversarial_header_scaling_stays_bounded():
    # 64 KiB through 1 MiB: the old deferred parser took seconds then tens of
    # seconds as size doubled. Ten seconds leaves ample CI scheduling headroom.
    start = time.monotonic()
    results = [
        type_policy.blocked_container(_repeated_header(size // 5))
        for size in (64 * 1024, 128 * 1024, 256 * 1024, 512 * 1024, 1024 * 1024)
    ]
    assert time.monotonic() - start < 10
    assert all(results)


@pytest.mark.parametrize("case", ["parameters", "field", "block", "folded", "leading-space"])
def test_raw_header_budgets_precede_structured_parsing(monkeypatch, case):
    headers = {
        "parameters": b"Content-Type: application/octet-stream" + b"; a=b" * 129 + b"\n",
        "field": b"Content-Disposition: attachment; filename=" + b"a" * 32768 + b"\n",
        "block": b"X-Synthetic: " + b"a" * 900 + b"\n",
        "folded": b"Content-Disposition: attachment" + b"\n ; a=b" * 129 + b"\n",
        "leading-space": b"X-Synthetic:" + b" " * 32768 + b"a\n",
    }[case]
    if case == "block":
        headers *= 73
    fetch = type_policy.policy.EmailPolicy.header_fetch_parse
    parsed = []

    def structured_parse(self, name, value):
        parsed.append(name)
        return fetch(self, name, value)

    monkeypatch.setattr(type_policy.policy.EmailPolicy, "header_fetch_parse", structured_parse)
    assert type_policy.blocked_container(headers + b"\nsynthetic")
    assert parsed == []


def test_normal_folded_headers_have_rfc_headroom():
    headers = b"Content-Type: application/octet-stream" + b"\n ; a=b" * 64
    headers += b"\nX-Synthetic: " + b"a" * 980 + b"\n\nsynthetic"
    assert not type_policy.blocked_container(headers)


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_filing_never_parses_unchanged_container_on_event_loop(client, monkeypatch, sandbox):
    raw = _mail("forward.eml", _nested_zip(_padded_zip(active=False)))
    ctx, row = await _ready(client, monkeypatch, "loop-container-policy@example.com", raw)
    # Prepare the ready item with the configured remote extractor. This toggle
    # exercises filing's unchanged MIME path; disabled extraction fails closed.
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    parser = type_policy.BytesParser
    loop_thread = threading.get_ident()
    loop_calls = []

    def off_loop_parser(*args, **kwargs):
        if threading.get_ident() == loop_thread:
            loop_calls.append(True)
        return parser(*args, **kwargs)

    monkeypatch.setattr(type_policy, "BytesParser", off_loop_parser)
    response = await _file(client, ctx, row)
    assert response.status_code == 200
    assert loop_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["zip-member", "decrypted-file"])
async def test_transformed_message_container_is_refused_without_parsing(
    client, monkeypatch, source
):
    raw = (
        _mail("reports.zip", _zip("safe.txt"))
        if source == "zip-member"
        else _mail("forward.eml", b"Subject: Synthetic\n\nbody")
    )
    ctx, row = await _ready(client, monkeypatch, "transformed-container-policy@example.com", raw)

    async def prepare(sources, *, family_id, **kwargs):
        assert str(family_id) == ctx.unit_id
        file = (
            PreparedFile(0, "nested.eml", "message/rfc822", b"Subject: Synthetic\n\nbody")
            if source == "zip-member"
            else PreparedFile(0, None, sources[0].content_type, b"Subject: Decrypted\n\nbody")
        )
        return PreparationResult((file,), 1, len(file.data))

    monkeypatch.setattr(filing, "prepare_upload_isolated", prepare)
    parts = (
        []
        if source == "zip-member"
        else [{"part_id": "2", "include": True, "password": "synthetic"}]
    )
    loop_thread = threading.get_ident()
    parser = type_policy.BytesParser
    loop_calls = []

    def off_loop_parser(*args, **kwargs):
        if threading.get_ident() == loop_thread:
            loop_calls.append(True)
        return parser(*args, **kwargs)

    monkeypatch.setattr(type_policy, "BytesParser", off_loop_parser)
    response = await _file(client, ctx, row, parts=parts)
    assert response.status_code == 422
    assert response.json()["detail"] == "Blocked: it may contain files that run code"
    assert loop_calls == []
    async with _db.SessionLocal() as session:
        assert await session.scalar(select(Document.id)) is None
        assert await session.scalar(select(DocumentCollection.id)) is None
