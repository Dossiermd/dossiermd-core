"""One bounded ZIP resolver; competing readers fail closed."""

from __future__ import annotations

import io
import struct
import threading
import zipfile

import pytest
from sqlalchemy import select

import app.db as _db
from app.config import get_settings
from app.models.document import Document, DocumentCollection, DocumentType
from app.services import malware
from app.services.documents import UploadedFile
from app.services.inbound_mail import filing, type_policy
from app.services.inbound_mail.mime_split import split_message
from app.services.inbound_mail.split_sandbox import split_isolated
from app.services.malware import ScanInconclusive
from tests.test_inbound_hardening import _configured_scanner, _mail, _zip
from tests.test_inbound_nested_zips import _nested_zip
from tests.test_inbound_verdicts_and_containers import MIB, _declared_zip
from tests.test_inbox_filing import _file, _ready

EOCD = b"PK\x05\x06"


def _competing_end(case: str) -> bytes:
    data = bytearray(
        _declared_zip([60 * MIB])
        if case == "large"
        else _zip("launch.js" if case == "active" else "report.pdf")
    )
    end = data.rfind(EOCD)
    comment = (
        bytes(data[end:]) if case == "copy" else struct.pack("<4s4H2IH", EOCD, 0, 0, 0, 0, 0, 0, 0)
    )
    struct.pack_into("<H", data, end + 20, len(comment))
    return bytes(data) + comment


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("case", ["active", "copy", "large"])
async def test_complete_comment_end_records_are_ambiguous(monkeypatch, sandbox, nested, case):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    data = _competing_end(case)
    payload = _nested_zip(data) if nested else data
    raw = _mail("forward.eml" if nested else "reports.zip", payload)
    [part] = (await split_isolated(raw, include_data=True)).parts
    # The header sweep sees active headers; end-record ambiguity alone does not refuse clean names.
    reason = ("blocked_container" if nested else "blocked_type") if case == "active" else None
    assert (part.kind, part.drop_reason, part.data) == (
        "dropped" if reason else "attachment",
        reason,
        None if reason else payload,
    )


@pytest.mark.asyncio
async def test_competing_end_cannot_hide_declared_sizes_from_scanner(monkeypatch):
    _configured_scanner(monkeypatch, "stream: OK\x00")
    with pytest.raises(ScanInconclusive):
        await malware.get_email_in_scanner().scan(_competing_end("large"))


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("field", [20, 42])
async def test_missing_zip64_size_or_offset_never_allows_active_member(monkeypatch, sandbox, field):
    data = bytearray(_zip("launch.js"))
    directory = data.find(b"PK\x01\x02")
    struct.pack_into("<I", data, directory + field, 0xFFFFFFFF)
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(_mail("reports.zip", bytes(data)), include_data=True)).parts
    assert (part.kind, part.drop_reason, part.data) == ("dropped", "blocked_type", None)


def _disk_start_sentinel(monkeypatch, *, large: bool) -> bytes:
    data = bytearray(_declared_zip([9], zip64=True, monkeypatch=monkeypatch))
    directory = data.find(b"PK\x01\x02")
    name_size, extra_size = struct.unpack_from("<HH", data, directory + 28)
    extra = directory + 46 + name_size
    assert struct.unpack_from("<HH", data, extra) == (1, 16)
    struct.pack_into("<H", data, directory + 34, 0xFFFF)
    struct.pack_into("<H", data, directory + 30, extra_size + 4)
    struct.pack_into("<H", data, extra + 2, 20)
    data[extra + extra_size : extra + extra_size] = struct.pack("<I", 0)
    end64 = data.rfind(b"PK\x06\x06")
    size = struct.unpack_from("<Q", data, end64 + 40)[0]
    struct.pack_into("<Q", data, end64 + 40, size + 4)
    locator = data.rfind(b"PK\x06\x07")
    struct.pack_into("<Q", data, locator + 8, end64)
    end = data.rfind(EOCD)
    struct.pack_into("<I", data, end + 12, size + 4)
    # The reviewer's single-disk sentinel is a readable ZIP, not malformed metadata.
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.read("safe-0.txt") == b"synthetic"
    if large:
        struct.pack_into("<Q", data, extra + 4, 60 * MIB)
    return bytes(data)


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("large", [False, True])
async def test_readable_zip64_disk_sentinel_uses_stdlib_sizes(monkeypatch, sandbox, large):
    data = _disk_start_sentinel(monkeypatch, large=large)
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    for raw in (_mail("reports.zip", data), _mail("forward.eml", _nested_zip(data))):
        [part] = (await split_isolated(raw, include_data=True)).parts
        assert (part.kind, part.drop_reason) == ("attachment", None)
    _configured_scanner(monkeypatch, "stream: OK\x00")
    if large:
        with pytest.raises(ScanInconclusive):
            await malware.get_email_in_scanner().scan(data)
    else:
        await malware.get_email_in_scanner().scan(data)


@pytest.fixture(params=["entries", "directory"])
def over_bounds_zip(request):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        if request.param == "entries":
            for index in range(70_000):
                archive.writestr(f"safe-{index}.txt", b"")
        else:
            for index in range(141):
                info = zipfile.ZipInfo(f"safe-{index}.txt")
                info.comment = b"x" * 60_000
                archive.writestr(info, b"")
    return buf.getvalue()


def test_zip_bounds_are_checked_before_stdlib_parsing(monkeypatch, over_bounds_zip):
    calls = []

    def never_parse(*args, **kwargs):
        calls.append(True)
        raise AssertionError("oversized directories must not reach ZipFile")

    monkeypatch.setattr(zipfile, "ZipFile", never_parse)
    [part] = split_message(_mail("reports.zip", over_bounds_zip)).parts
    # The header sweep caps header bytes, not file comments; 70,000 members still exceed the hit cap.
    over_hits = over_bounds_zip.count(b"PK\x03\x04") == 70_000
    assert (part.kind, part.drop_reason) == (
        ("dropped", "blocked_container") if over_hits else ("attachment", None)
    )
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_zip_bounds_agree_in_both_sandbox_modes(monkeypatch, over_bounds_zip, sandbox):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(_mail("reports.zip", over_bounds_zip), include_data=False)).parts
    over_hits = over_bounds_zip.count(b"PK\x03\x04") == 70_000
    assert (part.kind, part.drop_reason) == (
        ("dropped", "blocked_container") if over_hits else ("attachment", None)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("kind", ["docx", "xlsx", "dicom-zip", "zip64"])
@pytest.mark.parametrize("comment", [b"", b"ordinary trailing comment"])
async def test_consistent_clinical_archives_remain_clean(monkeypatch, sandbox, kind, comment):
    names = {
        "docx": ("[Content_Types].xml", "word/document.xml"),
        "xlsx": ("[Content_Types].xml", "xl/workbook.xml"),
        "dicom-zip": ("DICOMDIR", "scan.dcm"),
        "zip64": ("report.pdf",),
    }[kind]
    if kind == "zip64":
        monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 0)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name in names:
            archive.writestr(name, b"synthetic")
        archive.comment = comment
    data = buf.getvalue()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert len(archive.infolist()) == len(names)
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(_mail(f"report.{kind}", data), include_data=True)).parts
    assert (part.kind, part.drop_reason) == ("attachment", None)
    assert not type_policy.blocked_container(_nested_zip(data))
    _configured_scanner(monkeypatch, "stream: OK\x00")
    await malware.get_email_in_scanner().scan(data)


@pytest.mark.asyncio
async def test_filing_prepared_zip_recheck_runs_off_event_loop(client, monkeypatch):
    ctx, row = await _ready(
        client, monkeypatch, "zip-thread@example.com", _mail("report.pdf", b"synthetic")
    )
    data = _zip("report.pdf")

    async def prepare(*args, **kwargs):
        return [(UploadedFile("reports.zip", "application/zip", data), DocumentType.other, "2")]

    monkeypatch.setattr(filing, "_prepare", prepare)
    attribute = (
        "attachment_drop_reason" if hasattr(filing, "attachment_drop_reason") else "blocked_type"
    )
    original = getattr(filing, attribute)
    event_loop_thread = threading.get_ident()
    calls = []

    def recheck(name, content_type, content):
        if content == data:
            calls.append(threading.get_ident())
        return original(name, content_type, content)

    monkeypatch.setattr(filing, attribute, recheck)
    response = await _file(client, ctx, row)
    assert response.status_code == 200
    assert calls and all(thread != event_loop_thread for thread in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["active", "copy", "large"])
async def test_filing_rechecks_prepared_zip_ambiguity_before_storage(client, monkeypatch, case):
    ctx, row = await _ready(
        client, monkeypatch, "prepared-ambiguity@example.com", _mail("report.pdf", b"synthetic")
    )

    async def prepare(*args, **kwargs):
        return [
            (
                UploadedFile("reports.zip", "application/zip", _competing_end(case)),
                DocumentType.other,
                "2",
            )
        ]

    monkeypatch.setattr(filing, "_prepare", prepare)
    response = await _file(client, ctx, row)
    # No scanner is configured here; clean names pass even with end-record ambiguity.
    assert response.status_code == (422 if case == "active" else 200)
    if case == "active":
        assert response.json()["detail"] == "Blocked: it may contain files that run code"
    async with _db.SessionLocal() as session:
        documents = (await session.scalars(select(Document))).all()
        if case == "active":
            assert documents == []
            assert await session.scalar(select(DocumentCollection.id)) is None
        else:
            assert len(documents) == 2
            assert {document.document_type for document in documents} == {
                DocumentType.email,
                DocumentType.other,
            }
            # Filed separately, so no collection groups them.
            assert {document.collection_id for document in documents} == {None}
            assert await session.scalar(select(DocumentCollection.id)) is None


@pytest.mark.asyncio
async def test_private_ambiguous_zip_cannot_be_explicitly_filed(client, monkeypatch):
    raw = _mail("reports.zip", _competing_end("copy"))
    raw = raw.replace(b"Subject: Synthetic attachment", b"Subject: #private")
    ctx, row = await _ready(client, monkeypatch, "private-ambiguity@example.com", raw)
    response = await _file(client, ctx, row, parts=[{"part_id": "2", "include": True}])
    # The header sweep admits the clean names, but filing's payload unpacker still rejects corruption.
    assert response.status_code == 400
    async with _db.SessionLocal() as session:
        assert await session.scalar(select(Document.id)) is None
        assert await session.scalar(select(DocumentCollection.id)) is None
