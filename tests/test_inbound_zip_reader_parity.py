"""Reader parity: trailers, decoy ends, fake locators and stored inner ZIPs."""

from __future__ import annotations

import io
import struct
import zipfile

import pytest

from app.config import get_settings
from app.services import malware
from app.services.inbound_mail import type_policy
from app.services.inbound_mail.split_sandbox import split_isolated
from app.services.malware import ScanInconclusive
from tests.test_inbound_hardening import _configured_scanner, _mail, _zip
from tests.test_inbound_verdicts_and_containers import MIB, _declared_zip
from tests.test_inbound_zip_evidence import clinical_marker_file as clinical_marker_file
from tests.test_inbound_zip_resolver import over_bounds_zip as over_bounds_zip

EOCD = b"PK\x05\x06"
TRAILERS = [b"\0", b"x" * 100, b"\r\n"]


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("trailer", TRAILERS)
@pytest.mark.parametrize("active", [False, True])
async def test_trailers_do_not_hide_the_directory(monkeypatch, sandbox, trailer, active):
    data = _zip("launch.js" if active else "report.pdf") + trailer
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.namelist() == ["launch.js" if active else "report.pdf"]
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(_mail("reports.zip", data), include_data=True)).parts
    assert (part.kind, part.drop_reason) == (
        ("dropped", "blocked_type") if active else ("attachment", None)
    )
    _configured_scanner(monkeypatch, "stream: OK\x00")
    if not active:
        await malware.get_email_in_scanner().scan(data)


@pytest.mark.asyncio
@pytest.mark.parametrize("trailer", TRAILERS)
async def test_trailers_do_not_hide_over_limit_declared_sizes(monkeypatch, trailer):
    _configured_scanner(monkeypatch, "stream: OK\x00")
    with pytest.raises(ScanInconclusive):
        await malware.get_email_in_scanner().scan(_declared_zip([60 * MIB]) + trailer)


def _decoy_directory(*, fitting: bool) -> bytes:
    # Exact controller probe (b): B's non-fitting end is inside A's fitting comment.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("launch.js", "WScript.Echo(1)")
    data = buf.getvalue()
    end = data.rfind(EOCD)
    size, offset = struct.unpack_from("<II", data, end + 12)
    name = b"readme.txt"
    directory = (
        struct.pack(
            "<4s6H3I5H2I",
            b"PK\x01\x02",
            20,
            20,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            len(name),
            0,
            0,
            0,
            0,
            0,
            0,
        )
        + name
    )
    decoy = struct.pack("<4s4H2IH", EOCD, 0, 0, 1, 1, len(directory), 0, 0 if fitting else 0xFFFF)
    comment = directory + decoy
    original = struct.pack("<4s4H2IH", EOCD, 0, 0, 1, 1, size, offset, len(comment))
    return data[:end] + original + comment


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("fitting", [False, True])
async def test_decoy_directory_cannot_disagree_with_backward_readers(monkeypatch, sandbox, fitting):
    data = _decoy_directory(fitting=fitting)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.namelist() == ["readme.txt"]
    assert (
        type_policy.attachment_drop_reason("reports.zip", "application/zip", data) == "blocked_type"
    )
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(_mail("reports.zip", data), include_data=False)).parts
    assert (part.kind, part.drop_reason) == ("dropped", "blocked_type")


def _fake_locator() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        info = zipfile.ZipInfo("launch.js")
        info.comment = b"A" * 40 + struct.pack("<4sIQI", b"PK\x06\x07", 0, 12345, 1)
        archive.writestr(info, "WScript.Echo(1)")
    return buf.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_fake_zip64_end_cannot_erase_classic_directory_evidence(monkeypatch, sandbox):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        info = zipfile.ZipInfo("launch.js")
        info.comment = struct.pack("<4sQ2H2I4Q", b"PK\x06\x06", 44, 45, 45, 0, 0, 0, 0, 0, 0)
        info.comment += struct.pack("<4sIQI", b"PK\x06\x07", 0, 12345, 1)
        archive.writestr(info, "WScript.Echo(1)")
    data = buf.getvalue()
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(_mail("reports.zip", data), include_data=True)).parts
    assert (part.kind, part.drop_reason) == ("dropped", "blocked_type")


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_fake_zip64_locator_is_ambiguous_not_non_zip(monkeypatch, sandbox):
    data = _fake_locator()
    with pytest.raises(zipfile.BadZipFile):
        zipfile.ZipFile(io.BytesIO(data))
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(_mail("reports.zip", data), include_data=True)).parts
    assert (part.kind, part.drop_reason) == ("dropped", "blocked_type")


def _stored_inner(inner: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("report.pdf", b"synthetic")
        archive.writestr("inner.zip", inner)  # last payload end is near the outer end
    return buf.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("active", [False, True])
async def test_stored_inner_end_is_not_a_competing_outer_record(monkeypatch, sandbox, active):
    data = _stored_inner(_zip("launch.js" if active else "report.pdf"))
    assert data[-65558:].count(EOCD) == 2
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(_mail("reports.zip", data), include_data=True)).parts
    # The header sweep reads plaintext stored-inner headers without recursively unpacking.
    assert (part.kind, part.drop_reason) == (
        ("dropped", "blocked_type") if active else ("attachment", None)
    )
    assert type_policy.attachment_drop_reason("reports.zip", "application/zip", data) == (
        "blocked_type" if active else None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_stored_inner_directory_does_not_consume_outer_bounds(monkeypatch, sandbox):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for index in range(141):
            info = zipfile.ZipInfo(f"safe-{index}.txt")
            info.comment = b"x" * 60_000
            archive.writestr(info, b"")
    data = _stored_inner(buf.getvalue())
    assert data[-65558:].count(EOCD) == 2
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(_mail("reports.zip", data), include_data=False)).parts
    assert (part.kind, part.drop_reason) == ("attachment", None)


def test_bounds_apply_to_last_record_before_public_parsing(monkeypatch, over_bounds_zip):
    calls = []

    def never_parse(*args, **kwargs):
        calls.append(True)
        raise AssertionError("over-budget last directory must not be parsed")

    monkeypatch.setattr(zipfile, "ZipFile", never_parse)
    # Directory comments are excluded from the header-byte cap.
    over_hits = over_bounds_zip.count(b"PK\x03\x04") == 70_000
    assert type_policy.resolve_zip(over_bounds_zip).drop_reason == (
        "blocked_container" if over_hits else None
    )
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_complete_stray_marker_without_directory_is_kept(
    monkeypatch, clinical_marker_file, sandbox
):
    name, content_type, clinical = clinical_marker_file
    data = clinical + struct.pack("<4s4H2IH", EOCD, 0, 0, 1, 1, 2, 0, 0)
    assert data[-24:-20] != b"PK\x01\x02"
    assert type_policy.resolve_zip(data) == type_policy.ZipResolution()
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(_mail(name, data, content_type), include_data=True)).parts
    assert (part.kind, part.drop_reason) == ("attachment", None)
    _configured_scanner(monkeypatch, "stream: OK\x00")
    await malware.get_email_in_scanner().scan(data)


@pytest.mark.parametrize("error", [MemoryError, RecursionError])
def test_public_parser_resource_errors_are_ambiguous(monkeypatch, error):
    data = _zip("report.pdf")

    def resource_error(*args, **kwargs):
        raise error("synthetic resource refusal")

    monkeypatch.setattr(zipfile, "ZipFile", resource_error)
    assert type_policy.attachment_drop_reason("reports.zip", "application/zip", data) is None


def test_resolved_directory_start_must_match_last_record(monkeypatch):
    data = _zip("report.pdf")
    original = zipfile.ZipFile

    class MismatchedReader(original):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.start_dir -= 1

    monkeypatch.setattr(zipfile, "ZipFile", MismatchedReader)
    # The header sweep no longer constructs a reader or consumes its selected-directory attribute.
    assert type_policy.resolve_zip(data).drop_reason is None


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("decoy_directory", [False, True])
async def test_both_zip64_end_placements_are_checked_for_evidence(
    monkeypatch, sandbox, decoy_directory
):
    monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 0)
    data = _zip("launch.js")
    end64 = data.rfind(b"PK\x06\x06")
    # The locator's relative offset lands on a decoy end in the preamble. Only
    # locator-minus-56 leads to the real directory. Neither placement may hide it.
    prefix = bytearray(b"p" * (end64 + 100))
    prefix[end64 : end64 + 56] = data[end64 : end64 + 56]
    if decoy_directory:
        size = struct.unpack_from("<Q", data, end64 + 40)[0]
        prefix[end64 - size : end64] = data[end64 - size : end64]
        struct.pack_into("<QQ", prefix, end64 + 24, 0, 0)
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (
        await split_isolated(_mail("reports.zip", bytes(prefix) + data), include_data=True)
    ).parts
    assert part.kind == "dropped"
    assert part.drop_reason == "blocked_type"
