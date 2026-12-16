"""Child-only ZIP inventory validation and monotonic decoded-output admission."""

import io
import struct
import zipfile
import zlib

import pytest

from app.services.zip_decode import ZipBudget, admit_zip, prepare_upload
from parser_runner.contract import ParserFailure, UploadPart
from tests.zip_fixtures import (
    adversarial_zip,
    forge_declared_sizes,
    nested_zip_chain,
    overlapping_zip,
    zip_bytes,
)
from tests.zip_fixtures import aes_zip as _aes_zip
from tests.zip_fixtures import zipcrypto_zip as _zipcrypto_zip


def budget(*, files=200, total=100 * 1024**2, per_file=25 * 1024**2):
    return ZipBudget(files, total, per_file)


def prepare(raw, *, name="bundle.zip", password=None, limits=None, preserve_protected=False):
    return prepare_upload(
        (UploadPart(raw, "application/zip", name, password),),
        budget=limits or budget(),
        preserve_protected=preserve_protected,
    )


@pytest.mark.parametrize("codec", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA, 93])
def test_unsupported_codec_is_rejected_before_any_decoder(monkeypatch, codec):
    source_codec = codec if codec != 93 else zipfile.ZIP_STORED
    raw = forge_declared_sizes(
        zip_bytes({"value.txt": b"x" * 4096}, compression=source_codec), size=1, codec=codec
    )
    calls = []

    def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError("decoder opened")

    monkeypatch.setattr(zipfile.ZipFile, "open", forbidden)
    with pytest.raises(ParserFailure, match="invalid_archive"):
        admit_zip(raw, budget=budget())
    assert calls == []


def test_failed_member_bytes_are_never_refunded():
    limits = budget(files=2, total=10, per_file=10)
    limits.start_file()
    limits.consume(b"123456")
    limits.member_failed()
    assert (limits.used_files, limits.used_bytes) == (1, 6)
    limits.start_file()
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        limits.consume(b"78901")
    assert limits.used_bytes == 11


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
@pytest.mark.parametrize("depth", [64, 256])
def test_deep_nested_zip_is_one_opaque_member(compression, depth):
    outer, inner = nested_zip_chain(depth=depth, compression=compression)
    result = prepare(outer)
    assert len(result.files) == result.used_files == 1
    assert result.files[0].filename == "inner.zip"
    assert result.files[0].data == inner
    assert result.used_bytes == len(inner)


@pytest.mark.parametrize(
    "case", ["shared_local_offset", "partial_data_overlap", "central_directory_alias"]
)
def test_overlapping_physical_entries_are_refused(case):
    with pytest.raises(ParserFailure, match="invalid_archive"):
        admit_zip(overlapping_zip(case), budget=budget())


def test_overlap_is_invalid_archive_even_when_declared_sizes_exceed_budget():
    with pytest.raises(ParserFailure, match="invalid_archive"):
        admit_zip(overlapping_zip("partial_data_overlap"), budget=budget(per_file=1))


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
@pytest.mark.parametrize("dimension", ["files", "total", "per_file"])
def test_exact_limits_pass_and_plus_one_refuses(compression, dimension):
    limits = {"files": 2, "total": 10, "per_file": 5}
    files = {"a.txt": b"12345", "b.txt": b"67890"}
    result = prepare(zip_bytes(files, compression=compression), limits=budget(**limits))
    assert (result.used_files, result.used_bytes) == (2, 10)
    limits[dimension] -= 1
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        prepare(zip_bytes(files, compression=compression), limits=budget(**limits))


@pytest.mark.parametrize("first_is_zip", [False, True])
def test_loose_and_zip_parts_share_a_request_budget(first_is_zip):
    first = (
        UploadPart(zip_bytes({"first.txt": b"123456"}), "application/zip", "one.zip")
        if first_is_zip
        else UploadPart(b"123456", "text/plain", "one.txt")
    )
    second = UploadPart(zip_bytes({"second.txt": b"78901"}), "application/zip", "two.zip")
    limits = budget(files=2, total=10, per_file=10)
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        prepare_upload((first, second), budget=limits)
    assert limits.used_bytes >= 6


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_forged_small_size_never_authorizes_unbounded_output(compression):
    raw = forge_declared_sizes(
        zip_bytes({"result.txt": b"x" * 1000000}, compression=compression), size=1
    )
    limits = budget(total=100, per_file=100)
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        prepare(raw, limits=limits)
    assert 100 < limits.used_bytes <= 101


def test_empty_archive_refuses_and_apple_sidecars_and_directories_are_skipped():
    with pytest.raises(ParserFailure, match="invalid_archive"):
        prepare(zip_bytes({}))
    result = prepare(
        zip_bytes(
            {
                "folder/": b"",
                "__MACOSX/._scan": b"noise",
                "folder/._scan": b"noise",
                "folder/scan.pdf": b"%PDF",
            }
        )
    )
    assert len(result.files) == result.used_files == 1
    assert result.files[0].filename == "scan.pdf"
    assert result.used_bytes == 4


def test_docx_and_loose_name_remain_opaque():
    raw = zip_bytes({"word/document.xml": b"<clinical/>"})
    result = prepare_upload(
        (
            UploadPart(
                raw,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "document.docx",
            ),
        ),
        budget=budget(),
    )
    assert result.files[0].filename is None
    assert result.files[0].data == raw


@pytest.mark.parametrize(
    "kind",
    ["duplicate", "local_method", "local_flags", "truncated", "eocd_count", "zip64_bad_locator"],
)
def test_malformed_inventory_refuses(kind):
    raw = bytearray(zip_bytes({"a.txt": b"one", "b.txt": b"two"}))
    central = struct.unpack_from("<I", raw, len(raw) - 6)[0]
    if kind == "duplicate":
        raw[central + 46 : central + 51] = b"b.txt"
    elif kind == "local_method":
        struct.pack_into("<H", raw, 8, 8)
    elif kind == "local_flags":
        struct.pack_into("<H", raw, 6, 1)
    elif kind == "truncated":
        raw = raw[:-1]
    elif kind == "eocd_count":
        struct.pack_into("<HH", raw, len(raw) - 14, 3, 3)
    else:
        struct.pack_into("<HH", raw, len(raw) - 14, 65535, 65535)
    with pytest.raises(ParserFailure, match="invalid_archive"):
        admit_zip(bytes(raw), budget=budget())


def test_directory_record_limit_precedes_zipfile_allocation(monkeypatch):
    raw = zip_bytes({f"folder{i}/": b"" for i in range(4097)})
    monkeypatch.setattr(
        zipfile.ZipFile, "__init__", lambda *a, **kw: pytest.fail("ZipFile allocated")
    )
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        admit_zip(raw, budget=budget())


def test_directory_metadata_limit_precedes_zipfile_allocation(monkeypatch):
    raw = zip_bytes({("x" * 16000) + str(i) + "/": b"" for i in range(263)})
    monkeypatch.setattr(
        zipfile.ZipFile, "__init__", lambda *a, **kw: pytest.fail("ZipFile allocated")
    )
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        admit_zip(raw, budget=budget())


@pytest.mark.parametrize("dimension", ["records", "metadata"])
def test_directory_work_is_aggregate_across_zip_parts(dimension):
    if dimension == "records":
        raw = zip_bytes({**{f"folder{i}/": b"" for i in range(2048)}, "scan.txt": b"x"})
    else:
        raw = zip_bytes({**{"x" * 16000 + str(i) + "/": b"" for i in range(132)}, "scan.txt": b"x"})
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        prepare_upload(
            (
                UploadPart(raw, "application/zip", "one.zip"),
                UploadPart(raw, "application/zip", "two.zip"),
            ),
            budget=budget(),
        )


def test_zip64_local_header_and_full_directory_are_supported():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        with archive.open("scan.txt", "w", force_zip64=True) as member:
            member.write(b"clinical result")
    raw = out.getvalue()
    assert prepare(raw).files[0].data == b"clinical result"
    end = len(raw) - 22
    count = struct.unpack_from("<H", raw, end + 10)[0]
    size, offset = struct.unpack_from("<II", raw, end + 12)
    record = struct.pack(
        "<4sQHHIIQQQQ", b"PK\x06\x06", 44, 45, 45, 0, 0, count, count, size, offset
    )
    locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, end, 1)
    eocd = struct.pack("<4s4H2IH", b"PK\x05\x06", 0, 0, 65535, 65535, 0xFFFFFFFF, 0xFFFFFFFF, 0)
    assert prepare(raw[:end] + record + locator + eocd).files[0].data == b"clinical result"


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_streaming_data_descriptor_is_validated(compression):
    class NonSeeking(io.BytesIO):
        def seek(self, *args):
            raise io.UnsupportedOperation()

    out = NonSeeking()
    with zipfile.ZipFile(out, "w", compression=compression) as archive:
        archive.writestr("scan.txt", b"clinical result")
    raw = out.getvalue()
    assert prepare(raw).files[0].data == b"clinical result"
    damaged = bytearray(raw)
    descriptor = raw.index(b"PK\x07\x08")
    damaged[descriptor + 4] ^= 1
    with pytest.raises(ParserFailure, match="invalid_archive"):
        admit_zip(bytes(damaged), budget=budget())


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
@pytest.mark.parametrize("version", [1, 2])
def test_aes_allowed_codecs_use_bounded_decode(compression, version):
    raw = _aes_zip(compression=compression, version=version)
    result = prepare(raw, password="clinical-password")
    assert result.files[0].data == b"clinical result" * 100
    with pytest.raises(ParserFailure, match="password_required"):
        prepare(raw)
    with pytest.raises(ParserFailure, match="zip_password_invalid"):
        prepare(raw, password="wrong-password")


@pytest.mark.parametrize("compression", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_aes_inner_unsupported_codec_refused_before_crypto(monkeypatch, compression):
    from pyzipper.zipfile_aes import AESZipDecrypter

    raw = _aes_zip(compression=compression)
    monkeypatch.setattr(AESZipDecrypter, "__init__", lambda *a, **kw: pytest.fail("AES opened"))
    with pytest.raises(ParserFailure, match="invalid_archive"):
        admit_zip(raw, budget=budget())


@pytest.mark.parametrize("case", ["version", "vendor", "strength", "truncated", "conflicting"])
def test_aes_extras_are_closed_and_consistent(case):
    raw = bytearray(_aes_zip())
    local_extra = 30 + len(b"scan.txt")
    central = struct.unpack_from("<I", raw, len(raw) - 6)[0]
    central_extra = central + 46 + len(b"scan.txt")
    if case == "version":
        struct.pack_into("<H", raw, local_extra + 4, 3)
        struct.pack_into("<H", raw, central_extra + 4, 3)
    elif case == "vendor":
        raw[local_extra + 6 : local_extra + 8] = b"XX"
        raw[central_extra + 6 : central_extra + 8] = b"XX"
    elif case == "strength":
        raw[local_extra + 8] = raw[central_extra + 8] = 4
    elif case == "truncated":
        struct.pack_into("<H", raw, central_extra + 2, 8)
    else:
        struct.pack_into("<H", raw, local_extra + 9, 8)
    with pytest.raises(ParserFailure, match="invalid_archive"):
        admit_zip(bytes(raw), budget=budget())


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_zipcrypto_passwords_and_crc_failure_are_distinct(compression):
    raw, payload = _zipcrypto_zip(compression=compression)
    assert prepare(raw, password="clinical-password").files[0].data == payload
    with pytest.raises(ParserFailure, match="password_required"):
        prepare(raw)
    with pytest.raises(ParserFailure, match="zip_password_invalid"):
        prepare(raw, password="wrong-password")
    damaged = bytearray(raw)
    damaged[30 + len(b"scan.txt") + 12 + 2] ^= 1
    with pytest.raises(ParserFailure, match="invalid_archive"):
        prepare(bytes(damaged), password="clinical-password")


def test_aes_authentication_failure_is_invalid_archive():
    raw = bytearray(_aes_zip())
    central = struct.unpack_from("<I", raw, len(raw) - 6)[0]
    raw[central - 1] ^= 1
    with pytest.raises(ParserFailure, match="invalid_archive"):
        prepare(bytes(raw), password="clinical-password")


def test_arbitrary_crypto_runtime_error_is_not_a_password_failure(monkeypatch):
    from pyzipper.zipfile_aes import AESZipDecrypter

    raw = _aes_zip()

    def unavailable(*args, **kwargs):
        raise RuntimeError("synthetic non-password failure")

    monkeypatch.setattr(AESZipDecrypter, "__init__", unavailable)
    with pytest.raises(ParserFailure, match="invalid_archive"):
        prepare(raw, password="clinical-password")


@pytest.mark.parametrize(
    "error",
    [
        zlib.error,
        EOFError,
        OSError,
        ValueError,
        RuntimeError,
        NotImplementedError,
        zipfile.BadZipFile,
    ],
)
def test_member_decoder_errors_have_fixed_invalid_archive_code(monkeypatch, error):
    from app.services import zip_decode

    def broken(*args, **kwargs):
        raise error("synthetic decoder detail")

    monkeypatch.setattr(zip_decode, "_decode", broken)
    with pytest.raises(ParserFailure, match="^invalid_archive$"):
        prepare(zip_bytes({"scan.txt": b"clinical result"}))


@pytest.mark.parametrize("encrypted", [False, True])
def test_crc_failure_is_invalid_archive(encrypted):
    raw = bytearray(_aes_zip() if encrypted else zip_bytes({"scan.txt": b"clinical result"}))
    central = struct.unpack_from("<I", raw, len(raw) - 6)[0]
    # A consistent incorrect CRC must not be reported as a wrong password.
    for offset in (14, central + 16):
        struct.pack_into("<I", raw, offset, 123)
    with pytest.raises(ParserFailure, match="invalid_archive"):
        prepare(bytes(raw), password="clinical-password" if encrypted else None)


def test_nonzip_decrypt_growth_uses_remaining_output_budget(monkeypatch):
    from app.services import decrypt

    seen = []
    monkeypatch.setattr(
        decrypt, "detect_protected_kind", lambda data: "office" if data == b"ole" else None
    )

    def grow(data, password, kind, *, max_output_bytes):
        seen.append(max_output_bytes)
        return b"expanded"

    monkeypatch.setattr(decrypt, "decrypt_file", grow)
    limits = budget(files=2, total=10, per_file=9)
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        prepare_upload(
            (
                UploadPart(b"12345", "text/plain", "one.txt"),
                UploadPart(b"ole", "application/octet-stream", "two.doc", "password"),
            ),
            budget=limits,
        )
    assert seen == [5]


def test_email_preserves_missing_password_opaque_zip():
    raw = _aes_zip()
    result = prepare(raw, preserve_protected=True)
    assert result.files[0].filename is None
    assert result.files[0].data == raw
    assert result.used_bytes == len(raw)


def test_opaque_protected_zip_charges_raw_file_instead_of_declared_expansion():
    raw = forge_declared_sizes(_aes_zip(compression=zipfile.ZIP_DEFLATED), size=100 * 1024**2 + 1)
    result = prepare(
        raw, preserve_protected=True, limits=budget(files=1, total=len(raw), per_file=len(raw))
    )
    assert len(result.files) == result.used_files == 1
    assert result.files[0].data == raw
    assert result.used_bytes == len(raw)
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        prepare(raw, password="clinical-password")


def test_protected_zip_probe_does_not_charge_opaque_expansion():
    from app.services.zip_decode import probe_protection

    raw = forge_declared_sizes(_aes_zip(compression=zipfile.ZIP_DEFLATED), size=100 * 1024**2 + 1)
    result = probe_protection(raw, "application/zip", "opaque.zip")
    assert result.kind == "zip" and result.needs_password


def test_protection_probe_uses_closed_inventory_without_decode(monkeypatch):
    from app.services.zip_decode import probe_protection

    raw = _aes_zip()
    monkeypatch.setattr(zlib, "decompressobj", lambda *a, **kw: pytest.fail("decoder opened"))
    protected = probe_protection(raw, "application/zip", "opaque.zip")
    assert protected.kind == "zip" and protected.needs_password
    docx = probe_protection(raw, "application/octet-stream", "opaque.docx")
    assert docx.kind is None and not docx.needs_password


def test_preparation_keeps_source_part_indices_and_safe_member_types():
    result = prepare_upload(
        (
            UploadPart(b"plain", "text/plain", "opaque.txt"),
            UploadPart(zip_bytes({"folder/page.html": b"<html>"}), "application/zip", "opaque.zip"),
        ),
        budget=budget(),
    )
    assert [file.part_index for file in result.files] == [0, 1]
    assert result.files[0].filename is None
    assert result.files[1].filename == "page.html"
    assert result.files[1].content_type == "application/octet-stream"


def test_decrypt_sink_refuses_before_retention_and_keeps_limit_code(monkeypatch):
    import msoffcrypto

    from app.services.decrypt import decrypt_file

    class Office:
        def __init__(self, stream):
            pass

        def load_key(self, **kwargs):
            pass

        def decrypt(self, stream):
            stream.write(b"123456")

    monkeypatch.setattr(msoffcrypto, "OfficeFile", Office)
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        decrypt_file(b"ole", "password", "office", max_output_bytes=5)


@pytest.mark.parametrize(
    "case",
    [
        "forged_stored",
        "forged_deflate",
        "bzip2",
        "lzma",
        "unknown_codec",
        "aes_bzip2",
        "aes_lzma",
        "crc_plain",
        "crc_aes",
        "crc_zipcrypto",
        "directory_records",
        "directory_metadata",
        "directory_extra",
        "zero_entries",
        "truncated",
    ],
)
def test_shared_actual_runtime_adversaries_have_the_expected_controlled_failure(case):
    expected = (
        "input_limit_exceeded"
        if case
        in (
            "forged_deflate",
            "directory_records",
            "directory_metadata",
            "directory_extra",
            "zero_entries",
        )
        else "invalid_archive"
    )
    raw = adversarial_zip(case)
    assert len(raw) <= 25 * 1024**2
    with pytest.raises(ParserFailure, match=expected):
        prepare(raw, password="clinical-password")


def test_actual_pdf_decrypt_enforces_output_limit():
    import pikepdf

    from app.services.decrypt import decrypt_file

    with pikepdf.new() as pdf:
        pdf.add_blank_page(page_size=(200, 200))
        out = io.BytesIO()
        pdf.save(out, encryption=pikepdf.Encryption(user="password", owner="password"))
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        decrypt_file(out.getvalue(), "password", "pdf", max_output_bytes=5)
