"""Filename work is linear and reader-visible overrun names are refused."""

from __future__ import annotations

import asyncio
import io
import struct
import time
import zipfile
from uuid import UUID

import pytest

from app.config import get_settings
from app.models.document import DocumentType
from app.schemas.inbound_mail import InboxPartOut
from app.services import malware
from app.services.inbound_mail import filing, mime_split, type_policy
from app.services.inbound_mail.split_sandbox import split_isolated
from app.services.inbound_mail.types import SplitPart
from app.services.malware import ScanInconclusive
from tests.test_inbound_hardening import _configured_scanner, _mail, _zip
from tests.test_inbound_verdicts_and_containers import MIB
from tests.test_inbound_zip_evidence import _inconsistent_zip
from tests.test_inbound_zip_name_inspection import (
    HEADER_BUDGET,
    _binary_mail,
    _header,
    _unicode_path,
)


def _openers(size: int) -> str:
    return ("=?x?q?a" * ((size + 6) // 7))[:size]


@pytest.mark.parametrize("words", [1, 2, 10, 11])
def test_encoded_word_limit_matches_the_stored_name(monkeypatch, words):
    name = " ".join(["=?utf-8?q?a?="] * (words - 1) + ["=?utf-8?q?a.pdf?="])
    original = type_policy.decode_header
    calls = []

    def decode(value):
        calls.append(value.count("=?"))
        return original(value)

    monkeypatch.setattr(type_policy, "decode_header", decode)
    expected = "a" * words + ".pdf" if words <= 10 else name
    assert mime_split.safe_filename(name, "2", "application/pdf") == expected
    assert calls == ([words] if words <= 10 else [])


@pytest.mark.parametrize(
    "name", ["report.pdf", "launch.js", "vbaProject.bin", "=?utf-8?q?report.pdf?="]
)
def test_member_effective_names_are_computed_once(monkeypatch, name):
    original = type_policy.safe_filename
    calls = []

    def sanitize(*args):
        calls.append(1)
        return original(*args)

    monkeypatch.setattr(type_policy, "safe_filename", sanitize)
    assert type_policy._blocked_member(name) == (name in ("launch.js", "vbaProject.bin"))
    assert len(calls) == 1


def test_incomplete_encoded_word_scaling_is_linear():
    # Exact reviewer shape, at bounded input sizes; the slack tolerates CI scheduling.
    timings = {}
    for size in (8, 16, 32, 64):
        name = _openers(size * 1024)
        start = time.perf_counter()
        stored = type_policy.safe_filename(name, "2", "application/pdf")
        timings[size] = time.perf_counter() - start
        assert stored == name[:200]
        print(f"FILENAME_MEASURE kib={size} seconds={timings[size]:.6f}")
    assert sum(timings.values()) < 1
    assert timings[64] <= 6 * timings[16] + 0.1


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_mime_split_decodes_ordinary_encoded_filenames(monkeypatch, sandbox):
    raw = _mail("placeholder.pdf", b"synthetic", "application/pdf").replace(
        b'filename="placeholder.pdf"',
        b'filename="=?utf-8?q?report?= =?utf-8?q?_=C3=9Cbersicht.pdf?="',
    )
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(raw, include_data=True)).parts
    assert (part.kind, part.filename, part.drop_reason) == (
        "attachment",
        "report Übersicht.pdf",
        None,
    )


@pytest.mark.asyncio
async def test_filing_uses_the_same_encoded_filename_sanitizer(configured_parser_client):
    name = "=?utf-8?q?report?= =?utf-8?q?_=C3=9Cbersicht.pdf?="
    data = _zip(name)
    part = SplitPart(
        part_id="2",
        kind="attachment",
        filename="reports.zip",
        content_type="application/zip",
        size=len(data),
        drop_reason=None,
        data=data,
    )
    summary = InboxPartOut(
        part_id="2",
        kind="attachment",
        filename="reports.zip",
        content_type="application/zip",
        size=len(data),
        suggested_type=DocumentType.letter,
    )
    [(prepared, _type, _source)] = await filing._prepare(
        {"2": part}, [(summary, None)], family_id=UUID(int=1)
    )
    assert prepared.filename == "report Übersicht.pdf"


def _overrun_alias() -> bytes:
    data = bytearray(_zip("readme.txt"))
    central = data.find(b"PK\x01\x02")
    data[central + 46 : central + 56] = b"launch.js "
    struct.pack_into("<H", data, central + 28, 65535)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.namelist() == ["launch.js "]
    return bytes(data)


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("case", ["large", "alias"])
async def test_reader_visible_overrun_names_are_refused(monkeypatch, sandbox, case):
    data = _inconsistent_zip("record-overrun", large=True) if case == "large" else _overrun_alias()
    if case == "large":
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            [info] = archive.infolist()
            assert (info.filename, info.file_size) == ("safe-0.txt", 62914560)
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    assert type_policy.resolve_zip(data).drop_reason == "blocked_container"
    assert type_policy.zip_exceeds_scan_limits(data, 50 * MIB, 100 * MIB)
    [part] = (await split_isolated(_mail("reports.zip", data), include_data=True)).parts
    assert (part.kind, part.drop_reason, part.data) == ("dropped", "blocked_container", None)
    assert type_policy.blocked_container(_mail("reports.zip", data))
    _configured_scanner(monkeypatch, "stream: OK\x00")
    with pytest.raises(ScanInconclusive):
        await malware.get_email_in_scanner().scan(data)


@pytest.mark.parametrize("central", [False, True])
@pytest.mark.parametrize("truncated", ["fixed", "name", "extra"])
def test_only_complete_fixed_headers_with_overrun_names_are_refused(central, truncated):
    extra = _unicode_path(b"launch.js")
    data = bytearray(_header(b"report.pdf", extra, central=central))
    if truncated == "fixed":
        data = data[:10]
        expected = None
    elif truncated == "name":
        data = data[: (46 if central else 30) + 3]
        expected = "blocked_container"
    else:
        # Declared extra area overruns, but its available complete alternate must be judged.
        struct.pack_into("<H", data, 30 if central else 28, 65535)
        expected = "blocked_type"
    assert type_policy.resolve_zip(bytes(data)).drop_reason == expected


def _opener_budget() -> bytes:
    record = _header(_openers(65535).encode(), central=True)
    copies, remaining = divmod(HEADER_BUDGET, len(record))
    assert remaining >= 46
    data = record * copies + _header(_openers(remaining - 46).encode(), central=True)
    assert len(data) == HEADER_BUDGET
    return data


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["child", "api-worker"])
async def test_worst_case_opener_names_fill_the_header_budget(monkeypatch, mode):
    # Fail fast on the old decoder: do not spend minutes on the unsafe 16 MiB input in RED.
    with monkeypatch.context() as gate:
        calls = []

        def unexpected_decode(_):
            calls.append(1)
            raise ValueError("decoder must not inspect opener-heavy names")

        gate.setattr(type_policy, "decode_header", unexpected_decode)
        name = _openers(65535)
        assert type_policy.safe_filename(name, "2", "application/pdf") == name[:200]
        assert not calls
    data = _opener_budget()
    monkeypatch.setattr(get_settings(), "parser_sandbox", mode == "child")
    start = time.perf_counter()
    if mode == "api-worker":
        result = await asyncio.to_thread(type_policy.resolve_zip, data)
        # The bound refuses the first canonical name's >10 remaining openers.
        assert result.drop_reason == "blocked_type"
        assert result.largest_member == 0
    else:
        [part] = (await split_isolated(_binary_mail(data), include_data=False)).parts
        assert (part.kind, part.drop_reason) == ("dropped", "blocked_type")
    elapsed = time.perf_counter() - start
    print(f"OPENER_SWEEP_MEASURE mode={mode} bytes={len(data)} seconds={elapsed:.3f}")
    assert elapsed < 30  # unchanged, generous ceiling below the child's 60 s CPU cap
