"""Browser names, nested magic, verified scanning and responsive filing."""

from __future__ import annotations

import asyncio
import gzip
import io
import struct
import time
from urllib.parse import quote

import pytest
import pyzipper
from sqlalchemy import select

import app.db as _db
from app.config import get_settings
from app.models.audit import AuditAction, AuditLog
from app.models.document import Document, DocumentCollection, DocumentType
from app.models.inbound_mail import InboundStatus
from app.services import malware
from app.services.documents import UploadedFile
from app.services.inbound_mail import filing, type_policy
from app.services.inbound_mail.constants import SCAN_MAX_FILE_BYTES
from app.services.inbound_mail.split_sandbox import split_isolated
from app.services.malware import ScanInconclusive, ScannerUnavailable
from tests.inbound_mail_helpers import auth, limits_canary_fixture, only_item, payload_of
from tests.inbound_mail_helpers import fake_clamd as fake_clamd
from tests.test_inbound_filename_bounds import _opener_budget, _openers
from tests.test_inbound_hardening import _mail, _zip
from tests.test_inbox_filing import _documents, _file, _ready

RR5 = ("=?utf-8?q?a?=" * 10) + "/=?utf-8?q?launch.js?="
DOUBLE = "=?utf-8?q?=3D=3Futf-8=3Fq=3Flaunch.js=3F=3D?="


@pytest.mark.parametrize("layers", [1, 2, 3, 4])
@pytest.mark.parametrize("active", [False, True])
def test_repeated_canonicalization_does_not_change_the_verdict(layers, active):
    name = "launch.js" if active else "report.pdf"
    for _ in range(layers):
        name = "=?utf-8?q?" + name.replace("=", "=3D").replace("?", "=3F") + "?="
    expected = "blocked_type" if active else None
    for _ in range(layers + 2):
        assert type_policy.attachment_drop_reason(name, "application/pdf", b"synthetic") == expected
        name = type_policy.safe_filename(name, "2", "application/pdf")


def _filename_mail(name, data=b"synthetic"):
    return _mail("marker.pdf", data, "application/pdf").replace(
        b'filename="marker.pdf"', b"filename*=UTF-8''" + quote(name, safe="").encode()
    )


@pytest.mark.parametrize("name", [RR5, DOUBLE, _openers(4096)], ids=["rr5", "double", "openers"])
def test_raw_and_canonical_names_have_the_same_browser_refusal(name):
    canonical = type_policy.safe_filename(name, "2", "application/pdf")
    for value in (name, canonical):
        assert (
            type_policy.attachment_drop_reason(value, "application/pdf", b"synthetic")
            == "blocked_type"
        )
        assert type_policy.resolve_zip(_zip(value)).drop_reason == "blocked_type"
        assert type_policy.blocked_container(_filename_mail(value))


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("name", [RR5, DOUBLE, _openers(4096)], ids=["rr5", "double", "openers"])
async def test_mime_policy_refuses_browser_active_names(monkeypatch, sandbox, name):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(_filename_mail(name), include_data=True)).parts
    assert (part.kind, part.drop_reason, part.data) == ("dropped", "blocked_type", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [RR5, DOUBLE])
async def test_preview_and_filing_cannot_reintroduce_browser_active_names(
    client, monkeypatch, name
):
    ctx, row = await _ready(client, monkeypatch, "browser-policy@example.com", _filename_mail(name))
    response = await client.get(
        f"/families/{ctx.unit_id}/inbox/{row.id}/parts/2", headers=auth(ctx.token)
    )
    assert response.status_code == 404
    response = await _file(client, ctx, row, parts=[{"part_id": "2", "include": True}])
    assert response.status_code == 422
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready


@pytest.mark.asyncio
async def test_prepared_file_recheck_judges_the_browser_name(client, monkeypatch):
    ctx, row = await _ready(client, monkeypatch, "prepared-browser@example.com")

    async def prepare(*args, **kwargs):
        return [(UploadedFile(RR5, "application/pdf", b"synthetic"), DocumentType.other, "2")]

    monkeypatch.setattr(filing, "_prepare", prepare)
    response = await _file(client, ctx, row)
    assert response.status_code == 422
    assert response.json()["detail"] == "Blocked: it may contain files that run code"
    async with _db.SessionLocal() as session:
        assert await session.scalar(select(Document.id)) is None
        assert await session.scalar(select(DocumentCollection.id)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_complete_nested_leaf_finds_the_deep_pe_target(monkeypatch, sandbox):
    data = bytearray(5000)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 4200)
    data[4200:4204] = b"PE\0\0"
    nested = _mail("report.pdf", bytes(data), "application/pdf")
    assert type_policy.blocked_container(nested)
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(_mail("forward.eml", nested), include_data=True)).parts
    assert (part.kind, part.drop_reason) == ("dropped", "blocked_container")


@pytest.mark.asyncio
async def test_canary_is_pinned_to_the_file_limit(fake_clamd):
    await malware.get_email_in_scanner().scan(b"synthetic")
    canaries = [data for data in fake_clamd.requests if data.startswith(b"\x1f\x8b")]
    assert len(canaries) == 1
    expanded = gzip.decompress(canaries[0])
    assert len(expanded) == SCAN_MAX_FILE_BYTES + 1024 * 1024
    assert expanded.count(0) == len(expanded)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        "stream: OK\x00",
        "stream: Eicar-Test-Signature FOUND\x00",
        "stream: Heuristics.Phishing.Email.SpoofedDomain FOUND\x00",
        "stream: NOTOK\x00",
        "stream: Heuristics.Limits.Exceeded.MaxFileSize FOUND\nstream: OK\x00",
    ],
)
async def test_unverified_daemon_never_vouches_for_mail(fake_clamd, reply, caplog):
    fake_clamd.canary_response = reply
    with pytest.raises(ScanInconclusive):
        await malware.get_email_in_scanner().scan(b"synthetic")
    assert fake_clamd.requests == [limits_canary_fixture()]
    assert "recreate" in caplog.text.lower() and "clamav" in caplog.text.lower()
    assert any(record.levelname == "ERROR" for record in caplog.records)


@pytest.mark.asyncio
async def test_canary_verification_is_process_cached_for_one_hour(monkeypatch, fake_clamd):
    now = [0.0]
    monkeypatch.setattr(malware, "monotonic", lambda: now[0], raising=False)
    await malware.get_email_in_scanner().scan(b"first")
    fake_clamd.canary_response = "stream: OK\x00"
    now[0] = 3599
    second = malware.EmailInScanner("synthetic-clamd", 3310, 1, True)
    await second.scan(b"second")
    now[0] = 3600
    with pytest.raises(ScanInconclusive):
        await second.scan(b"third")
    assert fake_clamd.requests == [
        limits_canary_fixture(),
        b"first",
        b"second",
        limits_canary_fixture(),
    ]


@pytest.mark.asyncio
async def test_unverified_reprobe_waits_sixty_seconds_then_recovers(monkeypatch, fake_clamd):
    now = [0.0]
    monkeypatch.setattr(malware, "monotonic", lambda: now[0], raising=False)
    fake_clamd.canary_response = "stream: OK\x00"
    for timestamp in (0, 59):
        now[0] = timestamp
        with pytest.raises(ScanInconclusive):
            await malware.get_email_in_scanner().scan(b"synthetic")
    fake_clamd.canary_response = "stream: Heuristics.Limits.Exceeded.MaxFileSize FOUND\x00"
    now[0] = 60
    await malware.get_email_in_scanner().scan(b"recovered")
    assert fake_clamd.requests == [limits_canary_fixture(), limits_canary_fixture(), b"recovered"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [OSError("synthetic connect failure"), TimeoutError()])
async def test_canary_transport_failures_are_unavailable(fake_clamd, failure):
    fake_clamd.canary_response = failure
    with pytest.raises(ScannerUnavailable) as caught:
        await malware.get_email_in_scanner().scan(b"synthetic")
    assert type(caught.value) is ScannerUnavailable


@pytest.mark.asyncio
async def test_concurrent_email_scans_share_one_canary(fake_clamd):
    await asyncio.gather(*[malware.get_email_in_scanner().scan(b"synthetic") for _ in range(8)])
    assert fake_clamd.requests.count(limits_canary_fixture()) == 1
    assert fake_clamd.requests.count(b"synthetic") == 8


def _protected_zip():
    buf = io.BytesIO()
    with pyzipper.AESZipFile(
        buf, "w", compression=pyzipper.ZIP_STORED, encryption=pyzipper.WZ_AES
    ) as archive:
        archive.setpassword(b"synthetic-password")
        archive.writestr("report.dat", b"x" * (20 * 1024 * 1024))
    return buf.getvalue()


@pytest.mark.asyncio
async def test_protected_zip_preparation_keeps_the_loop_responsive(client, monkeypatch):
    ctx, row = await _ready(
        client, monkeypatch, "prepare-thread@example.com", _mail("reports.zip", _protected_zip())
    )
    original = filing.prepare_upload_isolated
    entered, released = asyncio.Event(), asyncio.Event()
    responsive = []

    async def prepare(*args, **kwargs):
        entered.set()
        await asyncio.wait_for(released.wait(), timeout=2)
        responsive.append(True)
        return await original(*args, **kwargs)

    async def serve_while_preparing():
        await asyncio.wait_for(entered.wait(), timeout=10)
        # Exercise another API request before allowing preparation to continue.
        response = await client.get("/healthz")
        assert response.status_code == 200
        released.set()

    monkeypatch.setattr(filing, "prepare_upload_isolated", prepare)
    task = asyncio.create_task(serve_while_preparing())
    try:
        response = await _file(
            client,
            ctx,
            row,
            private=True,
            keep_email=False,
            parts=[{"part_id": "2", "include": True, "password": "synthetic-password"}],
        )
    finally:
        released.set()
        await task
    assert response.status_code == 200
    assert responsive == [True]
    [document] = await _documents(response.json()["document_ids"])
    assert document.size_bytes == 20 * 1024 * 1024


@pytest.mark.asyncio
async def test_filing_scans_share_one_deadline_and_write_nothing(client, monkeypatch, fake_clamd):
    ctx, row = await _ready(
        client, monkeypatch, "aggregate-scan@example.com", _mail("reports.zip", _zip("report.pdf"))
    )
    original_timeout = asyncio.timeout
    budgets = []

    def deadline(seconds):
        budgets.append(seconds)
        return original_timeout(0.05)

    async def stall_after_outer(data):
        if data.startswith(b"PK\x03\x04"):
            await asyncio.sleep(0.025)
            return "stream: OK\x00"
        await asyncio.Event().wait()

    fake_clamd.response = stall_after_outer
    monkeypatch.setattr(filing.asyncio, "timeout", deadline)
    monkeypatch.setattr(malware.get_email_in_scanner(), "_timeout", 1)
    start = time.perf_counter()
    response = await _file(client, ctx, row)
    assert time.perf_counter() - start < 2
    assert (response.status_code, response.json()["detail"]) == (503, "malware_scanner_unavailable")
    assert budgets == [120]
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    assert all(await payload_of(row.id))  # the message is kept, re-sealed under the family's keys
    async with _db.SessionLocal() as session:
        assert await session.scalar(select(Document.id)) is None
        assert await session.scalar(select(DocumentCollection.id)) is None
        assert (
            await session.scalar(
                select(AuditLog.id).where(AuditLog.action == AuditAction.document_malware_blocked)
            )
            is None
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_canonical_opener_worst_case_is_bounded(monkeypatch, sandbox):
    data = _opener_budget()
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    start = time.perf_counter()
    [part] = (await split_isolated(_mail("reports.zip", data), include_data=False)).parts
    elapsed = time.perf_counter() - start
    print(f"R77_SWEEP_MEASURE sandbox={sandbox} bytes={len(data)} seconds={elapsed:.3f}")
    assert (part.kind, part.drop_reason) == ("dropped", "blocked_type")
    assert elapsed < 30
