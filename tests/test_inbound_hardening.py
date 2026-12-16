"""Hostile attachments never bypass Email-in scanning or type filtering."""

from __future__ import annotations

import binascii
import io
import struct
import zipfile
from email.message import EmailMessage

import pytest
from sqlalchemy import select

import app.db as _db
from app.config import get_settings
from app.models.ai_job import AiJob
from app.models.document import Document, DocumentCollection
from app.models.inbound_mail import InboundStatus
from app.services import ai_queue
from app.services.inbound_mail import process
from app.services.inbound_mail.mime_split import split_message
from app.services.inbound_mail.split_sandbox import split_isolated
from tests.inbound_mail_fixtures import forward_with_text_attachment
from tests.inbound_mail_helpers import (
    FakeClamd,
    auth,
    deliver,
    drain,
    only_item,
    patch_trust,
    setup_account,
    summary_of,
    trust,
)
from tests.test_inbox_filing import _documents, _file, _ready

SENDER = "maya@mail.example"
BLOCKED_EXTENSIONS = (
    "exe com scr pif dll ocx cpl sys drv msi msp mst appx appxbundle msix msixbundle "
    "bat cmd js jse vbs vbe wsf wsh ps1 psm1 psd1 hta sh bash zsh csh ksh fish py pyw pl rb php jar "
    "lnk url scf inf reg chm msc jnlp settingcontent-ms application xll "
    "iso img vhd vhdx dmg pkg deb rpm apk "
    "docm dotm xlsm xltm xlsb xlam pptm potm ppsm ppam sldm one "
    "html htm xhtml shtml mht mhtml svg svgz"
).split()
BLOCKED_CONTENT_TYPES = (
    "application/x-msdownload application/x-msdos-program application/x-dosexec "
    "application/vnd.microsoft.portable-executable application/x-msi application/x-ms-installer "
    "application/x-executable application/x-sharedlib application/x-mach-binary "
    "application/x-sh application/x-shellscript application/x-bat application/x-powershell "
    "application/javascript text/javascript application/ecmascript text/ecmascript "
    "text/vbscript application/x-vbscript application/hta application/java-archive "
    "application/x-java-archive application/x-ms-shortcut application/internet-shortcut "
    "application/x-iso9660-image application/x-apple-diskimage application/x-virtualbox-vhd "
    "application/x-apple-installer application/vnd.debian.binary-package "
    "application/x-debian-package application/x-rpm application/vnd.android.package-archive "
    "application/onenote application/vnd.ms-excel.sheet.binary.macroenabled.12 "
    "text/html application/xhtml+xml multipart/related image/svg+xml"
).split()


def _mail(filename: str, data: bytes, content_type: str = "application/octet-stream") -> bytes:
    msg = EmailMessage()
    msg["From"] = SENDER
    msg["Subject"] = "Synthetic attachment"
    msg.set_content("Please file the attachment.")
    main, sub = content_type.split("/", 1)
    msg.add_attachment(data, maintype=main, subtype=sub, filename=filename)
    return msg.as_bytes()


def _zip(*names: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name in names:
            # A fixed timestamp: the default is the clock, which would put a different byte
            # string in the parametrize id of each xdist worker and abort the run.
            archive.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), b"synthetic")
    return buf.getvalue()


def _pe() -> bytes:
    data = bytearray(128)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 96)
    data[96:100] = b"PE\0\0"
    return bytes(data)


@pytest.mark.parametrize("extension", BLOCKED_EXTENSIONS)
@pytest.mark.parametrize("include_data", [True, False])
def test_blocked_extensions_are_dropped_case_insensitively(extension, include_data):
    [part] = split_message(
        _mail("report." + extension.upper(), b"synthetic"), include_data=include_data
    ).parts
    assert (part.kind, part.drop_reason, part.data) == ("dropped", "blocked_type", None)


@pytest.mark.parametrize(
    "content_type", BLOCKED_CONTENT_TYPES + ["application/unknown.macroEnabled.12"]
)
def test_blocked_declared_types_override_safe_names(content_type):
    [part] = split_message(_mail("report.pdf", b"synthetic", content_type)).parts
    assert (part.kind, part.drop_reason, part.data) == ("dropped", "blocked_type", None)


@pytest.mark.parametrize(
    "data",
    [
        _pe(),
        b"\x7fELFpayload",
        b"#! /bin/sh\nsynthetic",
        *[
            magic + b"synthetic"
            for magic in (
                b"\xfe\xed\xfa\xce",
                b"\xce\xfa\xed\xfe",
                b"\xfe\xed\xfa\xcf",
                b"\xcf\xfa\xed\xfe",
                b"\xca\xfe\xba\xbe",
                b"\xbe\xba\xfe\xca",
                b"\xca\xfe\xba\xbf",
                b"\xbf\xba\xfe\xca",
            )
        ],
    ],
)
def test_executable_magic_overrides_safe_extension(data):
    [part] = split_message(_mail("report.pdf", data)).parts
    assert (part.kind, part.drop_reason, part.data) == ("dropped", "blocked_type", None)


@pytest.mark.parametrize(
    "filename", ["report.pdf", "report.docx", "report.xlsx", "report.pptx", "report.zip"]
)
@pytest.mark.parametrize(
    "member", ["payload.JS", "word/vbaProject.bin", "xl/VBAPROJECT.BIN", "nested/launch.LNK"]
)
def test_zip_directory_blocks_executing_members_without_extracting(filename, member, monkeypatch):
    def never_read(*args, **kwargs):
        raise AssertionError("ZIP type inspection must not decompress")

    data = _zip("safe.xml", member)
    monkeypatch.setattr(zipfile.ZipFile, "read", never_read)
    monkeypatch.setattr(zipfile.ZipFile, "open", never_read)
    [part] = split_message(_mail(filename, data)).parts
    assert (part.kind, part.drop_reason, part.data) == ("dropped", "blocked_type", None)


@pytest.mark.parametrize("zip64", [True, False])
def test_zip_directory_inspection_includes_late_members_and_zip64(monkeypatch, zip64):
    if zip64:
        monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 0)
    data = _zip(*[f"safe/{i}.txt" for i in range(5000)], "late/payload.JS")
    [part] = split_message(_mail("report.zip", data)).parts
    assert (part.kind, part.drop_reason, part.data) == ("dropped", "blocked_type", None)


@pytest.mark.parametrize("unicode_name", ["payload.exe", "word/vbaProject.bin"])
def test_zip_unicode_path_extra_cannot_hide_an_executing_member(unicode_name):
    name = unicode_name.encode("utf-8")
    info = zipfile.ZipInfo("safe.txt")
    info.extra = struct.pack("<HHBI", 0x7075, 5 + len(name), 1, binascii.crc32(b"safe.txt")) + name
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(info, b"synthetic")
    [part] = split_message(_mail("report.zip", buf.getvalue())).parts
    assert (part.kind, part.drop_reason, part.data) == ("dropped", "blocked_type", None)


def test_zip_null_terminated_member_cannot_hide_an_executing_extension():
    data = _zip("payload.exeXsafe.txt").replace(b"payload.exeXsafe.txt", b"payload.exe\0safe.txt")
    [part] = split_message(_mail("report.zip", data)).parts
    assert (part.kind, part.drop_reason, part.data) == ("dropped", "blocked_type", None)


@pytest.mark.parametrize(
    "extension",
    "xml pdf png jpg jpeg gif webp bmp tif tiff dcm docx xlsx pptx doc xls rtf txt csv zip ics eml msg".split()
    + [""],
)
def test_clinical_and_passive_files_remain_kept(extension):
    data = _zip("safe.xml") if extension == "zip" else b"synthetic" * 512
    if extension == "eml":  # Valid passive messages remain supported, not arbitrary bytes.
        data = b"Content-Type: text/plain\r\n\r\nSynthetic forwarded body"
    [part] = split_message(_mail("report" + ("." + extension if extension else ""), data)).parts
    assert part.kind == ("ics" if extension == "ics" else "attachment")
    assert part.drop_reason is None
    assert part.data == data


@pytest.mark.parametrize(
    "data",
    [
        b"MZ text only",
        b"MZ" + b"\0" * 62,
        b"MZ" + b"\xff" * 62,
        b"PK\x03\x04invalid",
        _zip("safe.xml", "nested.zip"),
    ],
)
def test_false_magic_malformed_zip_and_nonrecursive_zip_remain_kept(data):
    [part] = split_message(_mail("report.txt", data)).parts
    assert part.kind == "attachment" and part.data == data


@pytest.mark.parametrize(
    "content_type", ["text/calendar", "application/pkcs7-signature", "text/vcard", "image/png"]
)
def test_type_policy_precedes_invite_signature_vcard_and_pixel_rules(content_type):
    [part] = split_message(_mail("report.EXE", b"synthetic", content_type)).parts
    assert (part.kind, part.drop_reason) == ("dropped", "blocked_type")


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("include_data", [True, False])
async def test_policy_is_identical_in_child_and_thread_modes(monkeypatch, sandbox, include_data):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    msg = EmailMessage()
    msg.set_content("Synthetic body")
    for name, data in [
        ("report.exe", b"synthetic"),
        ("report.pdf", _pe()),
        ("report.docx", _zip("word/vbaProject.bin")),
        ("safe.xml", b"<ClinicalDocument/>"),
    ]:
        msg.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
    raw = msg.as_bytes()
    result = await split_isolated(raw, include_data=include_data)
    assert result == split_message(raw, include_data=include_data)
    assert [(p.kind, p.drop_reason) for p in result.parts] == [("dropped", "blocked_type")] * 3 + [
        ("attachment", None)
    ]


def _configured_scanner(monkeypatch, response=None):
    if response is None:
        error = OSError("synthetic outage")
        return FakeClamd(error, canary_response=error).install(monkeypatch)
    return FakeClamd(response).install(monkeypatch)


@pytest.mark.asyncio
async def test_real_email_scanner_retries_outage_even_when_uploads_fail_open(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "hardening-outage@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    _configured_scanner(monkeypatch)
    await deliver(forward_with_text_attachment(sender=SENDER, text="synthetic"), ctx.address)
    assert await ai_queue.process_next_ai_job(_db.SessionLocal)
    assert (await only_item(ctx.user_id)).status == InboundStatus.processing
    async with _db.SessionLocal() as session:
        job = await session.scalar(select(AiJob))
        assert job.status == "queued" and job.error == "ScannerUnavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["preview", "filing"])
@pytest.mark.parametrize(
    "response",
    [
        None,
        "INSTREAM size limit exceeded\x00",
        "stream: Heuristics.Limits.Exceeded.MaxFileSize FOUND",
    ],
)
async def test_real_email_scanner_blocks_preview_and_filing_when_uploads_fail_open(
    client, monkeypatch, surface, response
):
    raw = forward_with_text_attachment(sender=SENDER, subject="#private", text="synthetic")
    ctx, msg = await _ready(client, monkeypatch, "hardening-private@example.com", raw)
    _configured_scanner(monkeypatch, response)
    if surface == "preview":
        resp = await client.get(
            f"/families/{ctx.unit_id}/inbox/{msg.id}/parts/2", headers=auth(ctx.token)
        )
    else:
        resp = await _file(client, ctx, msg)
    assert resp.status_code == 503
    assert resp.json()["detail"] == "malware_scanner_unavailable"
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    async with _db.SessionLocal() as session:
        assert await session.scalar(select(Document.id)) is None
        assert await session.scalar(select(DocumentCollection.id)) is None
    audit = (await client.get(f"/families/{ctx.unit_id}/audit", headers=auth(ctx.token))).json()
    assert all(entry["action"] != "document_malware_blocked" for entry in audit)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    ["INSTREAM size limit exceeded\x00", "stream: Heuristics.Limits.Exceeded.MaxFileSize FOUND"],
)
async def test_inconclusive_parts_are_never_extracted_parsed_previewed_or_filed(
    client, monkeypatch, response
):
    ctx = await setup_account(client, monkeypatch, "hardening-inconclusive@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    _configured_scanner(monkeypatch, response)
    msg = EmailMessage()
    msg["From"] = SENDER
    msg.set_content("Please file.")
    msg.add_attachment(b"synthetic", maintype="text", subtype="plain", filename="results.txt")
    msg.add_attachment(
        b"BEGIN:VCALENDAR", maintype="text", subtype="calendar", filename="invite.ics"
    )
    msg.add_attachment(
        _zip("safe.xml"), maintype="application", subtype="zip", filename="reports.zip"
    )

    async def never_extract(*args):
        raise AssertionError("inconclusive parts must never be read")

    def never_parse(*args, **kwargs):
        raise AssertionError("inconclusive invites must never be parsed")

    monkeypatch.setattr(process, "extract_text_isolated", never_extract)
    monkeypatch.setattr(process, "parse_ics_isolated", never_parse)
    await deliver(msg.as_bytes(), ctx.address)
    await drain()
    row = await only_item(ctx.user_id)
    assert row.status == InboundStatus.ready
    assert (row.attachment_count, row.lab_hint_count, row.proposal_count) == (0, 0, 0)
    summary = await summary_of(row.id)
    assert [(p.kind, p.drop_reason, p.infected) for p in summary.parts] == [
        ("dropped", "unscanned", False)
    ] * 3
    for part in summary.parts:
        resp = await client.get(
            f"/families/{ctx.unit_id}/inbox/{row.id}/parts/{part.part_id}", headers=auth(ctx.token)
        )
        assert resp.status_code == 404
        resp = await _file(client, ctx, row, parts=[{"part_id": part.part_id, "include": True}])
        assert resp.status_code == 422
    _configured_scanner(monkeypatch, "stream: OK\x00")
    resp = await _file(client, ctx, row)
    assert resp.status_code == 200
    docs = await _documents(resp.json()["document_ids"])
    assert len(docs) == 1 and docs[0].document_type.value == "email"
    audit = (await client.get(f"/families/{ctx.unit_id}/audit", headers=auth(ctx.token))).json()
    assert all(entry["action"] != "document_malware_blocked" for entry in audit)


@pytest.mark.asyncio
async def test_an_inconclusive_part_does_not_hide_clean_attachments_or_email_text(
    client, monkeypatch
):
    ctx = await setup_account(client, monkeypatch, "hardening-mixed@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    daemon = _configured_scanner(monkeypatch, "stream: OK\x00")

    async def instream(data):
        return "INSTREAM size limit exceeded\x00" if data == b"unreadable" else "stream: OK\x00"

    async def extract(content_type, filename, data, **kwargs):
        assert data == b"safe attachment"
        return "Synthetic extracted text"

    async def appointments(text, reference_date, tz):
        assert "Synthetic email body" in text and "Synthetic extracted text" in text
        assert "unreadable" not in text
        return []

    daemon.response = instream
    monkeypatch.setattr(process, "extract_text_isolated", extract)
    monkeypatch.setattr(process, "extract_free_text", appointments)
    msg = EmailMessage()
    msg["From"] = SENDER
    msg.set_content("Synthetic email body")
    msg.add_attachment(
        b"unreadable", maintype="application", subtype="pdf", filename="left-out.pdf"
    )
    msg.add_attachment(b"safe attachment", maintype="text", subtype="plain", filename="safe.txt")
    await deliver(msg.as_bytes(), ctx.address)
    await drain()
    row = await only_item(ctx.user_id)
    assert row.status == InboundStatus.ready and row.attachment_count == 1
    summary = await summary_of(row.id)
    assert [(p.kind, p.drop_reason, p.infected) for p in summary.parts] == [
        ("dropped", "unscanned", False),
        ("attachment", None, False),
    ]
    resp = await _file(client, ctx, row)
    assert resp.status_code == 200
    documents = await _documents(resp.json()["document_ids"])
    assert {doc.filename for doc in documents} == {
        "email-" + row.received_at.date().isoformat() + ".eml",
        "safe.txt",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_blocked_parts_are_never_scanned_extracted_previewed_or_filed(
    client, monkeypatch, sandbox
):
    ctx = await setup_account(client, monkeypatch, "hardening-blocked@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)

    async def never_read(*args, **kwargs):
        raise AssertionError("blocked parts must never reach a scanner or extractor")

    class Scanner:
        scan = staticmethod(never_read)

    monkeypatch.setattr(process, "get_email_in_scanner", Scanner)
    monkeypatch.setattr(process, "extract_text_isolated", never_read)
    await deliver(_mail("report.exe", b"synthetic"), ctx.address)
    await drain()
    row = await only_item(ctx.user_id)
    assert row.status == InboundStatus.ready and row.attachment_count == 0
    [part] = (await summary_of(row.id)).parts
    assert (part.kind, part.drop_reason, part.infected) == ("dropped", "blocked_type", False)
    preview = await client.get(
        f"/families/{ctx.unit_id}/inbox/{row.id}/parts/{part.part_id}", headers=auth(ctx.token)
    )
    assert preview.status_code == 404
    filing = await _file(client, ctx, row, parts=[{"part_id": part.part_id, "include": True}])
    assert filing.status_code == 422
