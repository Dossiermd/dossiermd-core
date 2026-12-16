"""Every plaintext ZIP name is inspected, independently of reader selection."""

from __future__ import annotations

import io
import struct
import threading
import time
import zipfile

import pytest

from app.config import get_settings
from app.services import malware
from app.services.inbound_mail import type_policy
from app.services.inbound_mail.split_sandbox import split_isolated
from app.services.malware import ScanInconclusive
from tests.test_inbound_hardening import _configured_scanner, _mail, _zip
from tests.test_inbound_zip_reader_parity import _stored_inner
from tests.test_inbound_zip_resolver import _competing_end

CENTRAL = b"PK\x01\x02"
LOCAL = b"PK\x03\x04"
HEADER_BUDGET = 16 * 1024 * 1024


def _header(name: bytes = b"report.pdf", extra: bytes = b"", *, central=False, size=9) -> bytes:
    if central:
        fixed = struct.pack(
            "<4s6H3I5H2I",
            CENTRAL,
            20,
            20,
            0,
            0,
            0,
            0,
            0,
            9,
            size,
            len(name),
            len(extra),
            0,
            0,
            0,
            0,
            0,
        )
    else:
        fixed = struct.pack("<4s5H3I2H", LOCAL, 20, 0, 0, 0, 0, 0, 9, size, len(name), len(extra))
    return fixed + name + extra


def _unicode_path(name: bytes) -> bytes:
    # Deliberately wrong CRC; the sweep must judge every alternate name anyway.
    return struct.pack("<HHBI", 0x7075, len(name) + 5, 1, 0xDEADBEEF) + name


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("change", ["count-zero", "size-minus", "size-plus"])
async def test_end_record_fields_cannot_hide_active_names(monkeypatch, sandbox, change):
    data = bytearray(_zip("launch.js"))
    end = data.rfind(b"PK\x05\x06")
    if change == "count-zero":
        struct.pack_into("<HH", data, end + 8, 0, 0)
    else:
        size = struct.unpack_from("<I", data, end + 12)[0]
        struct.pack_into("<I", data, end + 12, size + (-1 if change == "size-minus" else 1))
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(_mail("reports.zip", bytes(data)), include_data=True)).parts
    assert (part.kind, part.drop_reason) == ("dropped", "blocked_type")


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("local_active", [False, True])
async def test_local_and_central_names_are_both_judged(monkeypatch, sandbox, local_active):
    data = bytearray(_zip("readme.txt"))
    hit = data.find(LOCAL if local_active else CENTRAL)
    name_start = hit + (30 if local_active else 46)
    data[name_start : name_start + 10] = b"launch.js "  # same byte length
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(_mail("reports.zip", bytes(data)), include_data=False)).parts
    assert (part.kind, part.drop_reason) == ("dropped", "blocked_type")


@pytest.mark.parametrize("central", [False, True])
def test_every_unicode_path_is_judged_despite_wrong_crc(central):
    data = _header(
        b"readme.txt", _unicode_path(b"report.pdf") + _unicode_path(b"launch.js"), central=central
    )
    assert (
        type_policy.attachment_drop_reason("reports.zip", "application/zip", data) == "blocked_type"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_real_zip_unicode_path_with_wrong_crc_is_blocked(monkeypatch, sandbox):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        info = zipfile.ZipInfo("readme.txt")
        info.extra = _unicode_path(b"launch.js")
        archive.writestr(info, b"synthetic")
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(_mail("reports.zip", buf.getvalue()), include_data=True)).parts
    assert (part.kind, part.drop_reason) == ("dropped", "blocked_type")


@pytest.mark.parametrize("central", [False, True])
@pytest.mark.parametrize("name", [b"launch.js\xc2\xa0", b"launch.js\xff"])
def test_flag_does_not_choose_the_only_name_decode(name, central):
    if name.endswith(b"\xc2\xa0"):
        assert name.decode("utf-8").strip() == "launch.js"
        assert not name.decode("cp437").strip().endswith(".js")
    else:
        assert name.decode("cp437").strip() == "launch.js"
        with pytest.raises(UnicodeDecodeError):
            name.decode("utf-8")
    assert (
        type_policy.attachment_drop_reason(
            "reports.zip", "application/zip", _header(name, central=central)
        )
        == "blocked_type"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("wrapper", ["stored-inner", "pdf"])
async def test_embedded_uncompressed_active_headers_are_seen(monkeypatch, sandbox, wrapper):
    inner = _zip("launch.js")
    data = _stored_inner(inner) if wrapper == "stored-inner" else b"%PDF-1.4\n%synthetic\n" + inner
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (
        await split_isolated(
            _mail("reports.zip" if wrapper == "stored-inner" else "report.pdf", data),
            include_data=True,
        )
    ).parts
    assert (part.kind, part.drop_reason) == ("dropped", "blocked_type")


def _header_bytes(*, extra: bool, budget: int) -> bytes:
    # Each name/extra length is within the unsigned 16-bit header field.
    if extra:
        record = _header(b"", _unicode_path(b"x" * 65526))
        fixed = 39  # local fixed + Unicode Path field/version/CRC

        def remaining_header(n):
            return _header(b"", _unicode_path(b"x" * (n - fixed)))
    else:
        record = _header(b"x" * 65535)
        fixed = 30

        def remaining_header(n):
            return _header(b"x" * (n - fixed))

    copies, remaining = divmod(budget, len(record))
    assert remaining >= fixed
    data = record * copies + remaining_header(remaining)
    assert len(data) == budget
    return data


@pytest.mark.parametrize("cap", ["hits", "names", "extras"])
def test_caps_stop_before_decoding_later_active_names(monkeypatch, cap):
    data = (
        _header(b"") * 131071
        if cap == "hits"
        else _header_bytes(extra=cap == "extras", budget=HEADER_BUDGET + 1)
    )
    data += _header(b"launch.js")
    original = type_policy._blocked_member
    decoded = []

    def inspect(name):
        decoded.append(len(name))
        assert name != "launch.js", "sweep decoded beyond its cap"
        return original(name)

    monkeypatch.setattr(type_policy, "_blocked_member", inspect)
    assert type_policy.resolve_zip(data).drop_reason == "blocked_container"
    assert sum(decoded) <= 2 * HEADER_BUDGET


@pytest.mark.parametrize("cap", ["hits", "names"])
def test_active_name_precedes_a_later_cap(cap):
    suffix = (
        _header(b"") * 131071
        if cap == "hits"
        else _header_bytes(extra=False, budget=HEADER_BUDGET + 1)
    )
    assert type_policy.resolve_zip(_header(b"launch.js") + suffix).drop_reason == "blocked_type"


@pytest.mark.asyncio
@pytest.mark.parametrize("configured", [False, True])
async def test_unresolved_central_size_is_over_limit_only_for_configured_scans(
    monkeypatch, configured
):
    # The inspection counts central sizes only when the exact name also has a local-header hit.
    data = _header() + _header(central=True, size=0xFFFFFFFF)
    assert type_policy.attachment_drop_reason("reports.zip", "application/zip", data) is None
    _configured_scanner(monkeypatch, "stream: OK\x00")
    if not configured:
        monkeypatch.setattr(get_settings(), "clamav_host", "")
    if configured:
        with pytest.raises(ScanInconclusive):
            await malware.get_email_in_scanner().scan(data)
    else:
        await malware.get_email_in_scanner().scan(data)


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("case", ["copied-end", "fake-locator"])
async def test_name_clean_corruption_is_kept_and_scanned(monkeypatch, sandbox, case):
    if case == "copied-end":
        data = _competing_end("copy")
    else:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            info = zipfile.ZipInfo("report.pdf")
            info.comment = b"A" * 40 + struct.pack("<4sIQI", b"PK\x06\x07", 0, 12345, 1)
            archive.writestr(info, b"synthetic")
        data = buf.getvalue()
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (await split_isolated(_mail("reports.zip", data), include_data=True)).parts
    assert (part.kind, part.drop_reason) == ("attachment", None)
    _configured_scanner(monkeypatch, "stream: OK\x00")
    await malware.get_email_in_scanner().scan(data)


@pytest.mark.parametrize("central", [False, True])
@pytest.mark.parametrize("truncated", ["fixed", "name"])
def test_incomplete_fixed_headers_or_names_are_skipped(central, truncated):
    data = _header(b"launch.js", central=central)
    data = data[:10] if truncated == "fixed" else data[:-1]
    # The name check amends only the complete-fixed-header/incomplete-name cases.
    expected = "blocked_container" if truncated == "name" else None
    assert type_policy.resolve_zip(data).drop_reason == expected


def test_incomplete_names_still_spend_the_fixed_header_budget():
    data = _header_bytes(extra=False, budget=HEADER_BUDGET)
    data += _header(b"launch.js")[:-9]  # complete fixed header, absent name
    assert type_policy.resolve_zip(data).drop_reason == "blocked_container"


@pytest.mark.asyncio
async def test_scanner_sweep_runs_off_the_event_loop(monkeypatch):
    _configured_scanner(monkeypatch, "stream: OK\x00")
    original = malware.zip_exceeds_scan_limits
    event_loop_thread = threading.get_ident()
    threads = []

    def inspect(*args):
        threads.append(threading.get_ident())
        return original(*args)

    monkeypatch.setattr(malware, "zip_exceeds_scan_limits", inspect)
    await malware.get_email_in_scanner().scan(_header(central=True))
    assert threads and all(thread != event_loop_thread for thread in threads)


def _binary_mail(data: bytes) -> bytes:
    # Avoid base64 expansion in the 26 MiB hostile-input measurement.
    return (
        b"Content-Type: multipart/mixed; boundary=synthetic-boundary\r\n\r\n"
        b"--synthetic-boundary\r\nContent-Type: text/plain\r\n\r\nSynthetic\r\n"
        b"--synthetic-boundary\r\nContent-Type: application/octet-stream\r\n"
        b'Content-Disposition: attachment; filename="reports.zip"\r\n'
        b"Content-Transfer-Encoding: binary\r\n\r\n" + data + b"\r\n--synthetic-boundary--\r\n"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize(
    "case", ["max-hits", "max-header-bytes", "max-header-zero-fields", "dense-26-mib"]
)
async def test_worst_case_stays_inside_child_limits(monkeypatch, sandbox, case):
    if case == "max-hits":
        data = _header(b"\xc2\xa0report.pdf") * 131070
    elif case == "max-header-bytes":
        data = _header_bytes(extra=True, budget=HEADER_BUDGET)
    elif case == "max-header-zero-fields":
        record = _header(b"", b"\0" * 65535)
        copies, remaining = divmod(HEADER_BUDGET, len(record))
        data = record * copies + _header(b"", b"\0" * (remaining - 30))
    else:
        data = (CENTRAL + LOCAL) * (26 * 1024 * 1024 // 8)
    raw = _binary_mail(data)
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    start = time.perf_counter()
    [part] = (await split_isolated(raw, include_data=False)).parts
    elapsed = time.perf_counter() - start
    print(f"SWEEP_MEASURE case={case} sandbox={sandbox} bytes={len(data)} seconds={elapsed:.3f}")
    assert elapsed < 30  # generous wall ceiling, also below the 60 s child CPU cap
    assert (part.kind, part.drop_reason) == (
        ("dropped", "blocked_container") if case == "dense-26-mib" else ("attachment", None)
    )
