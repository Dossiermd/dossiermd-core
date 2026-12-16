"""Validated ZIP evidence, directory consistency and real forwarding headers."""

from __future__ import annotations

import io
import struct
import time
import zipfile
import zlib
from email import policy
from email.parser import BytesParser

import pikepdf
import pydicom
import pytest
from PIL import Image
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, SecondaryCaptureImageStorage
from sqlalchemy import select

import app.db as _db
from app.config import get_settings
from app.models.document import Document, DocumentCollection
from app.models.inbound_mail import InboundStatus
from app.services import malware
from app.services.inbound_mail import filing, type_policy
from app.services.inbound_mail.split_sandbox import split_isolated
from app.services.malware import ScanInconclusive
from tests.inbound_mail_fixtures import png_bytes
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
from tests.test_inbound_nested_zips import _nested_zip, _repeated_header
from tests.test_inbound_verdicts_and_containers import MIB, _declared_zip
from tests.test_inbox_filing import _file, _ready

EOCD = b"PK\x05\x06"


@pytest.fixture(params=["pdf", "png", "dicom"])
def clinical_marker_file(request):
    """Genuine readable formats; the marker is data, with no complete ZIP end record."""
    if request.param == "pdf":
        buf = io.BytesIO()
        with pikepdf.new() as pdf:
            pdf.add_blank_page()
            pdf.save(buf)
        data = buf.getvalue() + b"%" + EOCD + b"\n"
        with pikepdf.open(io.BytesIO(data)) as pdf:
            assert len(pdf.pages) == 1
        return "report.pdf", "application/pdf", data
    if request.param == "png":
        chunk = b"tEXt" + b"note\x00" + EOCD
        data = png_bytes(64, 64, pad=3000)
        data = (
            data[:-12]
            + struct.pack(">I", len(chunk) - 4)
            + chunk
            + struct.pack(">I", zlib.crc32(chunk))
            + data[-12:]
        )
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            assert image.size == (64, 64)
        return "report.png", "image/png", data
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = SecondaryCaptureImageStorage
    meta.MediaStorageSOPInstanceUID = "1.2.826.0.1.3680043.10.999.1"
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    dataset = FileDataset(None, {}, file_meta=meta, preamble=b"\x00" * 128)
    dataset.SOPClassUID = meta.MediaStorageSOPClassUID
    dataset.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    dataset.Rows, dataset.Columns, dataset.SamplesPerPixel = 2, 4, 1
    dataset.PhotometricInterpretation = "MONOCHROME2"
    dataset.BitsAllocated, dataset.BitsStored, dataset.HighBit = 8, 8, 7
    dataset.PixelRepresentation = 0
    dataset.PixelData = b"\x00\x00" + EOCD + b"\x00\x00"
    buf = io.BytesIO()
    pydicom.dcmwrite(buf, dataset, enforce_file_format=True)
    data = buf.getvalue()
    assert pydicom.dcmread(io.BytesIO(data)).PixelData == dataset.PixelData
    return "report.dcm", "application/dicom", data


@pytest.mark.asyncio
@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("nested", [False, True])
async def test_real_clinical_files_with_stray_marker_are_kept(
    client, monkeypatch, clinical_marker_file, configured, sandbox, nested
):
    name, content_type, data = clinical_marker_file
    assert EOCD in data[-65558:]
    ctx = await setup_account(client, monkeypatch, "clinical-marker@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    _configured_scanner(monkeypatch, "stream: OK\x00")
    if not configured:
        monkeypatch.setattr(get_settings(), "clamav_host", "")
    raw = _mail(name, data, content_type)
    if nested:
        raw = _mail("forward.eml", raw)
    await deliver(raw, ctx.address)
    await drain()
    row = await only_item(ctx.user_id)
    if not sandbox:
        from tests.inbound_mail_helpers import payload_of

        assert row.status == InboundStatus.processing
        raw_ciphertext, summary = await payload_of(row.id)
        assert raw_ciphertext is not None and summary is None
        return  # Disabled protection is retryable; the encrypted original is retained.
    assert row.status == InboundStatus.ready
    [part] = (await summary_of(row.id)).parts
    assert (part.kind, part.drop_reason, part.infected) == ("attachment", None, False)
    await malware.get_email_in_scanner().scan(data)


@pytest.mark.parametrize("comment", [b"ordinary trailing comment", b"comment ends with " + EOCD])
def test_zip_comment_does_not_hide_the_real_end_record(comment):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("launch.js", b"synthetic")
        archive.comment = comment
    data = buf.getvalue()
    # The header sweep sees the active name regardless of an end-record-shaped comment.
    assert type_policy.resolve_zip(data).drop_reason == "blocked_type"
    assert not type_policy.zip_exceeds_scan_limits(data, 50 * MIB, 100 * MIB)


def _inconsistent_zip(case: str, *, large: bool = False) -> bytes:
    data = bytearray(_declared_zip([60 * MIB]) if large else _zip("safe.txt"))
    end = data.rfind(EOCD)
    size, offset = struct.unpack_from("<II", data, end + 12)
    if case == "zero-size":
        assert struct.unpack_from("<HH", data, end + 8) == (1, 1)
        struct.pack_into("<I", data, end + 12, 0)
    elif case == "short-size":
        struct.pack_into("<I", data, end + 12, size - 1)
    elif case == "count-zero":
        struct.pack_into("<HH", data, end + 8, 0, 0)
    elif case == "count-extra":
        struct.pack_into("<HH", data, end + 8, 2, 2)
    elif case == "count-disks":
        struct.pack_into("<HH", data, end + 8, 1, 2)
    elif case == "offset":
        struct.pack_into("<I", data, end + 16, offset + 1)
    elif case == "long-size":
        struct.pack_into("<I", data, end + 12, size + 1)
    elif case == "record-overrun":
        struct.pack_into("<H", data, offset + 28, 65535)
    return bytes(data)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "zero-size",
        "short-size",
        "count-zero",
        "count-extra",
        "count-disks",
        "offset",
        "long-size",
        "record-overrun",
    ],
)
async def test_inconsistent_directories_are_unvouched_and_quarantined(monkeypatch, case):
    data = _inconsistent_zip(case)
    _configured_scanner(monkeypatch, "stream: OK\x00")
    # End metadata does not gate names; the name check refuses a complete header with an overrun name.
    if case == "record-overrun":
        with pytest.raises(ScanInconclusive):
            await malware.get_email_in_scanner().scan(data)
    else:
        await malware.get_email_in_scanner().scan(data)
    assert type_policy.blocked_container(_nested_zip(data)) == (case == "record-overrun")
    assert not type_policy.blocked_type("reports.zip", "application/zip", data)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["count", "size", "offset"])
async def test_zip64_cannot_hide_inconsistent_classic_end_fields(monkeypatch, field):
    data = bytearray(_declared_zip([9], zip64=True, monkeypatch=monkeypatch))
    end = data.rfind(EOCD)
    if field == "count":
        struct.pack_into("<HH", data, end + 8, 0, 0)
    elif field == "size":
        struct.pack_into("<I", data, end + 12, 0)
    else:
        offset = struct.unpack_from("<I", data, end + 16)[0]
        struct.pack_into("<I", data, end + 16, offset + 1)
    _configured_scanner(monkeypatch, "stream: OK\x00")
    await malware.get_email_in_scanner().scan(bytes(data))
    assert not type_policy.blocked_container(_nested_zip(bytes(data)))


@pytest.mark.asyncio
async def test_empty_zip_offset_must_still_be_consistent(monkeypatch):
    data = bytearray(_zip())
    struct.pack_into("<I", data, 16, 1)
    _configured_scanner(monkeypatch, "stream: OK\x00")
    # An empty archive has no non-empty directory signature as evidence.
    await malware.get_email_in_scanner().scan(bytes(data))
    assert not type_policy.blocked_container(_nested_zip(bytes(data)))


@pytest.mark.parametrize("preamble", [b"", b"Harmless preamble\n"])
def test_zip64_sentinel_fields_and_comment_remain_valid(monkeypatch, preamble):
    data = bytearray(_declared_zip([9], zip64=True, monkeypatch=monkeypatch))
    end = data.rfind(EOCD)
    struct.pack_into("<HHII", data, end + 8, 65535, 65535, 0xFFFFFFFF, 0xFFFFFFFF)
    comment = b"trailing comment " + EOCD
    struct.pack_into("<H", data, end + 20, len(comment))
    data = preamble + bytes(data) + comment
    # The header sweep reads clean member headers and their ZIP64 sizes, ignoring end comments.
    assert type_policy.resolve_zip(data).drop_reason is None
    assert not type_policy.zip_exceeds_scan_limits(data, 50 * MIB, 100 * MIB)
    assert not type_policy.blocked_container(_nested_zip(data))


@pytest.mark.parametrize("field", ["record-size", "locator-offset", "locator-disk"])
def test_invalid_zip64_end_candidate_is_not_zip_evidence(monkeypatch, field):
    data = bytearray(_declared_zip([9], zip64=True, monkeypatch=monkeypatch))
    end = data.rfind(b"PK\x06\x06")
    locator = data.rfind(b"PK\x06\x07")
    if field == "record-size":
        struct.pack_into("<Q", data, end + 4, 45)
    elif field == "locator-offset":
        struct.pack_into("<Q", data, locator + 8, len(data) + 1)
    else:
        struct.pack_into("<I", data, locator + 4, 1)
    # The header sweep ignores malformed end metadata; these member names and sizes are clean.
    assert type_policy.resolve_zip(bytes(data)).drop_reason is None
    assert not type_policy.zip_exceeds_scan_limits(bytes(data), 50 * MIB, 100 * MIB)
    assert not type_policy.blocked_container(_nested_zip(bytes(data)))


@pytest.mark.parametrize("case", ["comment", "offset-outside", "extent-outside"])
def test_invalid_end_record_candidates_are_not_zip_evidence(case):
    data = bytearray(_zip("safe.txt"))
    end = data.rfind(EOCD)
    if case == "comment":
        struct.pack_into("<H", data, end + 20, 1)
    elif case == "offset-outside":
        struct.pack_into("<I", data, end + 16, len(data) + 1)
    else:
        struct.pack_into("<I", data, end + 12, len(data) + 1)
    # The header sweep judges member headers regardless of comment, offset and extent fields.
    assert not type_policy.zip_exceeds_scan_limits(bytes(data), 50 * MIB, 100 * MIB)
    assert not type_policy.blocked_container(_nested_zip(bytes(data)))


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("nested", [False, True])
async def test_zero_directory_claim_cannot_hide_a_declared_oversize_member(
    client, monkeypatch, sandbox, configured, nested
):
    ctx = await setup_account(client, monkeypatch, "zero-directory@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    _configured_scanner(monkeypatch, "stream: OK\x00")
    if not configured:
        monkeypatch.setattr(get_settings(), "clamav_host", "")
    data = _inconsistent_zip("zero-size", large=True)
    raw = _mail("forward.eml", _nested_zip(data)) if nested else _mail("reports.zip", data)
    await deliver(raw, ctx.address)
    await drain()
    row = await only_item(ctx.user_id)
    if not sandbox:
        from tests.inbound_mail_helpers import payload_of

        assert row.status == InboundStatus.processing
        raw_ciphertext, summary = await payload_of(row.id)
        assert raw_ciphertext is not None and summary is None
        return  # No local probe/extractor runs when the required remote service is disabled.
    assert row.status == InboundStatus.ready
    [part] = (await summary_of(row.id)).parts
    # Central declarations are guarded on a loose ZIP; encoded nested leaves rely on clamd.
    reason = "unscanned" if configured and not nested else None
    assert (part.kind, part.drop_reason, part.infected) == (
        "dropped" if reason else "attachment",
        reason,
        False,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["preview", "filing"])
async def test_private_zero_directory_claim_is_refused_before_unpack(client, monkeypatch, surface):
    raw = _mail("reports.zip", _inconsistent_zip("zero-size", large=True))
    raw = raw.replace(b"Subject: Synthetic attachment", b"Subject: #private")
    ctx, row = await _ready(client, monkeypatch, "private-zero-directory@example.com", raw)
    _configured_scanner(monkeypatch, "stream: OK\x00")

    original_prepare = filing.prepare_upload_isolated
    unpacked = []

    async def observe_prepare(*args, **kwargs):
        unpacked.append(True)
        return await original_prepare(*args, **kwargs)

    monkeypatch.setattr(filing, "prepare_upload_isolated", observe_prepare)
    response = (
        await client.get(f"/families/{ctx.unit_id}/inbox/{row.id}/parts/2", headers=auth(ctx.token))
        if surface == "preview"
        else await _file(client, ctx, row)
    )
    # The central-size sweep runs before preview/unpacking despite the zero extent.
    assert response.status_code == 503
    assert response.json()["detail"] == "malware_scanner_unavailable"
    assert unpacked == []
    async with _db.SessionLocal() as session:
        assert await session.scalar(select(Document.id)) is None
        assert await session.scalar(select(DocumentCollection.id)) is None


def _long_forward() -> bytes:
    ids = [f"<ref-{i:03}-{'x' * 102}@hospital.synthetic.invalid>" for i in range(100)]
    references = "References: " + "\r\n ".join(" ".join(ids[i : i + 2]) for i in range(0, 100, 2))
    assert 13_000 < len(references) < 15_000
    received = [
        f"Received: from mail{i}.synthetic.invalid by hospital.synthetic.invalid\r\n"
        f" with ESMTPS id synthetic-{i}; Fri, 02 Oct 2026 09:00:00 +0000"
        for i in range(40)
    ]
    dkim = [
        f"DKIM-Signature: v=1; a=rsa-sha256; d=synthetic.invalid; s=synthetic-{i};\r\n"
        " h=from:to:subject:date; bh=" + "A" * 44 + ";\r\n b=" + ("A" * 300 + "\r\n ") * 3
        for i in range(3)
    ]
    raw = (
        references + "\r\n" + "\r\n".join(received + dkim) + "\r\n"
        "Content-Type: application/pdf\r\nContent-Disposition: attachment;\r\n"
        " filename*0*=utf-8''r%C3%A9;\r\n filename*1*=sum%C3%A9.pdf\r\n\r\nsynthetic"
    ).encode()
    assert max(map(len, raw.splitlines())) < 400
    assert BytesParser(policy=policy.default).parsebytes(raw).get_filename() == "résumé.pdf"
    return raw


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_long_forwarding_headers_remain_supported(monkeypatch, sandbox):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(_mail("forward.eml", _long_forward()), include_data=False)).parts
    assert (part.kind, part.drop_reason) == ("attachment", None)


@pytest.mark.parametrize("header", ["Subject", "References", "Received", "DKIM-Signature"])
def test_parameter_cap_does_not_apply_to_unstructured_headers(header):
    raw = f"{header}: Synthetic".encode() + b"; value" * 200 + b"\r\n\r\nSynthetic body"
    assert not type_policy.blocked_container(raw)


def test_long_headers_and_repeated_parameter_scaling_stay_bounded():
    forward = _long_forward()
    start = time.monotonic()
    assert not type_policy.blocked_container(forward)
    sizes = [64 * 1024, 128 * 1024, 256 * 1024, 512 * 1024, 1024 * 1024]
    measurements = []
    for size in sizes:
        raw = _repeated_header(size // 5)
        case_start = time.monotonic()
        assert type_policy.blocked_container(raw)
        measurements.append(time.monotonic() - case_start)
    assert time.monotonic() - start < 10
    print("R72_SCALING_BYTES=" + ",".join(map(str, sizes)))
    print("R72_SCALING_SECONDS=" + ",".join(f"{elapsed:.6f}" for elapsed in measurements))
    print(f"R72_LONG_FORWARD_HEADER_BYTES={len(forward.split(b'\r\n\r\n', 1)[0])}")
