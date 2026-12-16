"""Review regressions: strict verdicts, effective names, containers and ZIP sizes."""

from __future__ import annotations

import io
import struct
import zipfile
from email import policy
from email.message import EmailMessage, Message
from email.parser import BytesParser

import pytest
from sqlalchemy import select

import app.db as _db
from app.config import get_settings
from app.models.document import Document, DocumentCollection
from app.models.inbound_mail import InboundStatus
from app.services import malware
from app.services.inbound_mail import filing, type_policy
from app.services.inbound_mail.constants import MAX_NESTING
from app.services.inbound_mail.mime_split import split_message
from app.services.inbound_mail.split_sandbox import split_isolated
from app.services.malware import ScanInconclusive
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
from tests.test_inbox_filing import _file, _ready

MIB = 1024 * 1024
EFFECTIVE_BLOCKED_NAMES = [
    "launch.exe.",
    "launch.js ",
    "launch.j\x01s",
    "=?utf-8?b?bGF1bmNoLmpz?=",
    'launch.j"s',
]


def _forward(depth: int, *, active: bool = False, wide: bool = False) -> bytes:
    msg = EmailMessage()
    msg.set_content("Synthetic forwarded body")
    if active:
        msg.add_attachment(
            b"synthetic", maintype="application", subtype="octet-stream", filename="launch.js"
        )
    if wide:
        for index in range(101):
            msg.add_attachment(
                b"synthetic",
                maintype="application",
                subtype="octet-stream",
                filename=f"safe-{index}.txt",
            )
    for _ in range(depth):
        outer = EmailMessage()
        outer.set_content("Synthetic forward")
        outer.add_attachment(msg)
        msg = outer
    return msg.as_bytes()


def _declared_zip(sizes: list[int], *, zip64: bool = False, monkeypatch=None) -> bytes:
    if zip64:
        monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 0)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for index in range(len(sizes)):
            archive.writestr(f"safe-{index}.txt", b"synthetic")
    data = bytearray(buf.getvalue())
    position = data.find(b"PK\x01\x02")
    for size in sizes:
        name_size, extra_size, comment_size = struct.unpack_from("<3H", data, position + 28)
        if zip64:
            extra = position + 46 + name_size
            assert struct.unpack_from("<H", data, extra)[0] == 1
            struct.pack_into("<Q", data, extra + 4, size)
        else:
            struct.pack_into("<I", data, position + 24, size)
        position += 46 + name_size + extra_size + comment_size
    return bytes(data)


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("include_data", [False, True])
@pytest.mark.parametrize("zipped", [False, True])
@pytest.mark.parametrize("name", EFFECTIVE_BLOCKED_NAMES)
async def test_effective_names_are_blocked_in_loose_and_zip_parts(
    monkeypatch, sandbox, include_data, zipped, name
):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    raw = _mail("reports.zip", _zip(name)) if zipped else _mail(name, b"synthetic")
    result = await split_isolated(raw, include_data=include_data)
    assert result == split_message(raw, include_data=include_data)
    [part] = result.parts
    assert (part.kind, part.drop_reason, part.data) == ("dropped", "blocked_type", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("include_data", [False, True])
@pytest.mark.parametrize("count", [0, 1])
async def test_zip_count_mismatch_still_inspects_all_directory_records(
    monkeypatch, sandbox, include_data, count
):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    data = bytearray(_zip("safe.txt", "launch.js"))
    end = data.rfind(b"PK\x05\x06")
    struct.pack_into("<HH", data, end + 8, count, count)
    [part] = (
        await split_isolated(_mail("reports.zip", bytes(data)), include_data=include_data)
    ).parts
    if count == 0:
        # The original concern remains readable, and the header sweep inspects its physical headers.
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            assert archive.namelist() == ["safe.txt", "launch.js"]
    assert (part.kind, part.drop_reason, part.data) == ("dropped", "blocked_type", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("include_data", [False, True])
@pytest.mark.parametrize(
    "case", ["script", "clean", "depth", "parts", "leaf", "malformed", "raw-fallback", "magic"]
)
async def test_unwalked_containers_are_validated_or_dropped(
    monkeypatch, sandbox, include_data, case
):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    raw = _forward(MAX_NESTING + 2, active=case == "script", wide=case == "parts")
    if case == "depth":
        raw = _forward(MAX_NESTING + 12)
    elif case == "leaf":
        raw = _mail("forward.eml", _forward(0, active=True))
    elif case == "malformed":
        raw = _mail(
            "forward.eml", b"Content-Type: multipart/mixed; boundary=missing\r\n\r\nmalformed"
        )
    elif case == "magic":
        nested = EmailMessage()
        nested.set_content("Synthetic body")
        nested.add_attachment(
            b"#! /bin/sh\nsynthetic",
            maintype="application",
            subtype="octet-stream",
            filename="safe.dat",
        )
        raw = _mail("forward.eml", nested.as_bytes())
    elif case == "raw-fallback":
        raw = (
            b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n--b\r\n'
            b"Content-Type: application/pdf\r\nContent-Disposition: attachment; filename*=utf-7''%2B2AA-.pdf\r\n\r\nx\r\n--b\r\n"
            b'Content-Type: application/octet-stream\r\nContent-Disposition: attachment; filename="launch.js"\r\n\r\nsynthetic\r\n--b--\r\n'
        )
    result = await split_isolated(raw, include_data=include_data)
    assert result == split_message(raw, include_data=include_data)
    [part] = result.parts
    if case == "clean":
        assert part.kind == "attachment" and part.drop_reason is None
        assert (part.data is not None) == include_data
    else:
        assert (part.kind, part.drop_reason, part.data) == ("dropped", "blocked_container", None)


def test_container_magic_probe_decodes_only_a_bounded_prefix(monkeypatch):
    nested = EmailMessage()
    nested.set_content("Synthetic body")
    nested.add_attachment(
        b"synthetic" * 100_000, maintype="application", subtype="octet-stream", filename="safe.dat"
    )
    probes = []

    def policy_probe(filename, content_type, data):
        probes.append(len(data))
        assert len(data) <= 4096
        return False

    monkeypatch.setattr(type_policy, "blocked_type", policy_probe)
    assert type_policy.blocked_container(nested.as_bytes()) is False
    assert probes and max(probes) == 4096


def test_container_does_not_decode_a_whole_leaf_to_find_its_shape(monkeypatch):
    nested = EmailMessage()
    nested.set_content("Synthetic body")
    nested.add_attachment(
        b"synthetic" * 100_000, maintype="application", subtype="octet-stream", filename="safe.dat"
    )
    raw = nested.as_bytes()
    original = Message.get_payload
    calls = []

    def get_payload(self, *args, **kwargs):
        if self.get_filename() == "safe.dat":
            calls.append(kwargs.get("decode", False))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Message, "get_payload", get_payload)
    assert type_policy.blocked_container(raw) is False
    assert calls == []


@pytest.mark.parametrize("encoding", ["base64", "quoted-printable", "8bit"])
@pytest.mark.parametrize("offset,blocked", [(4000, True), (4200, True)])
def test_encoded_magic_uses_the_first_four_kib(encoding, offset, blocked):
    data = bytearray(5000)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, offset)
    data[offset : offset + 4] = b"PE\0\0"
    nested = EmailMessage()
    nested.set_content("Synthetic body")
    nested.add_attachment(
        bytes(data),
        maintype="application",
        subtype="octet-stream",
        filename="safe.dat",
        cte=encoding,
    )
    raw = nested.as_bytes()
    decoded = (
        BytesParser(policy=policy.default)
        .parsebytes(raw)
        .get_payload()[-1]
        .get_payload(decode=True)
    )
    assert struct.unpack_from("<I", decoded, 0x3C)[0] == offset
    assert decoded[offset : offset + 4] == b"PE\0\0"
    assert type_policy.blocked_container(raw) is blocked


@pytest.mark.parametrize("encoding", ["base64", "quoted-printable", "8bit"])
def test_encoded_binary_magic_is_preserved(encoding):
    nested = EmailMessage()
    nested.set_content("Synthetic body")
    nested.add_attachment(
        b"\xfe\xed\xfa\xcfsynthetic",
        maintype="application",
        subtype="octet-stream",
        filename="safe.dat",
        cte=encoding,
    )
    assert type_policy.blocked_container(nested.as_bytes()) is True


@pytest.mark.parametrize("levels,blocked", [(10, False), (11, True)])
def test_container_walk_level_boundary(levels, blocked):
    nested = EmailMessage()
    nested.set_content("Synthetic body")
    for _ in range(levels - 1):
        outer = EmailMessage()
        outer["Content-Type"] = "message/rfc822"
        outer.set_payload([nested])
        nested = outer
    assert type_policy.blocked_container(nested.as_bytes()) is blocked


@pytest.mark.parametrize("parts,blocked", [(100, False), (101, True)])
def test_container_walk_part_boundary(parts, blocked):
    nested = EmailMessage()
    nested.set_content("Synthetic body")
    for index in range(parts - 2):  # multipart root + body + attachment leaves
        nested.add_attachment(
            b"synthetic",
            maintype="application",
            subtype="octet-stream",
            filename=f"safe-{index}.txt",
        )
    assert type_policy.blocked_container(nested.as_bytes()) is blocked


def test_container_parser_stops_building_nodes_at_the_part_limit(monkeypatch):
    raw = _forward(0, wide=True)
    original = EmailMessage.__init__
    created = 0

    def init(self, *args, **kwargs):
        nonlocal created
        created += 1
        original(self, *args, **kwargs)

    monkeypatch.setattr(EmailMessage, "__init__", init)
    assert type_policy.blocked_container(raw) is True
    assert created <= 100


def test_attached_eml_inside_an_eml_is_checked():
    raw = _mail("nested.eml", _forward(0, active=True))
    assert type_policy.blocked_container(raw) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_blocked_container_never_reaches_scanning_extraction_preview_or_storage(
    client, monkeypatch, sandbox
):
    from app.services.inbound_mail import process

    ctx = await setup_account(client, monkeypatch, "container-policy@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)

    async def never_read(*args, **kwargs):
        raise AssertionError("a blocked container must never be read")

    class Scanner:
        scan = staticmethod(never_read)

    monkeypatch.setattr(process, "get_email_in_scanner", Scanner)
    monkeypatch.setattr(process, "extract_text_isolated", never_read)
    await deliver(_mail("forward.eml", _forward(0, active=True)), ctx.address)
    await drain()
    row = await only_item(ctx.user_id)
    assert row.status == InboundStatus.ready and row.attachment_count == 0
    [part] = (await summary_of(row.id)).parts
    assert (part.kind, part.drop_reason, part.infected) == ("dropped", "blocked_container", False)
    preview = await client.get(
        f"/families/{ctx.unit_id}/inbox/{row.id}/parts/{part.part_id}", headers=auth(ctx.token)
    )
    assert preview.status_code == 404
    response = await _file(client, ctx, row, parts=[{"part_id": part.part_id, "include": True}])
    assert response.status_code == 422
    async with _db.SessionLocal() as session:
        assert await session.scalar(select(Document.id)) is None
        assert await session.scalar(select(DocumentCollection.id)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("zip64", [False, True])
@pytest.mark.parametrize(
    "sizes,oversize",
    [([60 * MIB], True), ([40 * MIB, 40 * MIB, 21 * MIB], True), ([50 * MIB, 50 * MIB], False)],
)
async def test_only_configured_email_scanner_checks_declared_zip_sizes(
    monkeypatch, configured, zip64, sizes, oversize
):
    data = _declared_zip(sizes, zip64=zip64, monkeypatch=monkeypatch)
    _configured_scanner(monkeypatch, "stream: OK\x00")
    if not configured:
        monkeypatch.setattr(get_settings(), "clamav_host", "")

    def never_decompress(*args, **kwargs):
        raise AssertionError("the declared-size guard must not unpack files")

    monkeypatch.setattr(zipfile.ZipFile, "open", never_decompress)
    monkeypatch.setattr(zipfile.ZipFile, "read", never_decompress)
    if configured and oversize:
        with pytest.raises(ScanInconclusive):
            await malware.get_email_in_scanner().scan(data)
    else:
        await malware.get_email_in_scanner().scan(data)
    await malware.get_scanner().scan(data)  # ordinary uploads retain the global policy


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("sizes", [[60 * MIB], [40 * MIB, 40 * MIB, 21 * MIB]])
async def test_processing_drops_declared_oversize_zip_only_with_scanner(
    client, monkeypatch, sandbox, configured, sizes
):
    ctx = await setup_account(client, monkeypatch, "size-guard@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    _configured_scanner(monkeypatch, "stream: OK\x00")
    if not configured:
        monkeypatch.setattr(get_settings(), "clamav_host", "")
    await deliver(_mail("reports.zip", _declared_zip(sizes)), ctx.address)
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
async def test_private_zip_is_refused_before_preview_or_unpack(client, monkeypatch, surface):
    msg = EmailMessage()
    msg["From"] = SENDER
    msg["Subject"] = "#private"
    msg.set_content("Synthetic body")
    msg.add_attachment(
        _declared_zip([60 * MIB]), maintype="application", subtype="zip", filename="reports.zip"
    )
    ctx, row = await _ready(client, monkeypatch, "private-size-guard@example.com", msg.as_bytes())
    _configured_scanner(monkeypatch, "stream: OK\x00")

    async def never_prepare(*args, **kwargs):
        raise AssertionError("size guard must run before unpacking")

    monkeypatch.setattr(filing, "prepare_upload_isolated", never_prepare)
    response = (
        await client.get(f"/families/{ctx.unit_id}/inbox/{row.id}/parts/2", headers=auth(ctx.token))
        if surface == "preview"
        else await _file(client, ctx, row)
    )
    assert response.status_code == 503
    assert response.json()["detail"] == "malware_scanner_unavailable"
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    async with _db.SessionLocal() as session:
        assert await session.scalar(select(Document.id)) is None
        assert await session.scalar(select(DocumentCollection.id)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["zip-member", "decrypted-file"])
async def test_prepared_files_are_revalidated_before_any_storage(client, monkeypatch, source):
    raw = (
        _mail("reports.zip", _zip("safe.txt"))
        if source == "zip-member"
        else _mail("report.pdf", b"synthetic")
    )
    ctx, row = await _ready(client, monkeypatch, "prepared-policy@example.com", raw)

    async def prepare(sources, *, family_id, **kwargs):
        assert str(family_id) == ctx.unit_id
        file = (
            PreparedFile(0, "launch.js ", "application/octet-stream", b"synthetic")
            if source == "zip-member"
            else PreparedFile(0, None, sources[0].content_type, b"#! /bin/sh\nsynthetic")
        )
        return PreparationResult((file,), 1, len(file.data))

    monkeypatch.setattr(filing, "prepare_upload_isolated", prepare)
    parts = (
        []
        if source == "zip-member"
        else [{"part_id": "2", "include": True, "password": "synthetic"}]
    )
    response = await _file(client, ctx, row, parts=parts)
    assert response.status_code == 422
    async with _db.SessionLocal() as session:
        assert await session.scalar(select(Document.id)) is None
        assert await session.scalar(select(DocumentCollection.id)) is None
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
