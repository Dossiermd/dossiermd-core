"""An imported archive can't expand past its caps, whatever its headers claim.

``ZipFile.read`` decompresses a whole member with a 2 GiB output limit before it compares the
result with the size the header declared, and a bzip2 or LZMA member with no limit at all. So
a few-megabyte archive that declares a 42-byte member passes every declared-size check and
then allocates gigabytes in one call. The import reads every member in bounded chunks and
accepts only stored or deflated members.
"""

from __future__ import annotations

import io
import json
import struct
import zipfile
import zlib

import pytest
from fastapi import HTTPException

from app.config import get_settings
from app.export import portable
from app.services import archive_import


def _lying_zip(name: str, payload: bytes, declared: int) -> bytes:
    """A deflated member whose local and central headers both claim ``declared`` bytes."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, payload)
    data = bytearray(buffer.getvalue())
    local = data.index(b"PK\x03\x04")
    struct.pack_into("<I", data, local + 22, declared)
    central = data.index(b"PK\x01\x02")
    struct.pack_into("<I", data, central + 24, declared)
    return bytes(data)


def _zip(name: str, payload: bytes, compression: int) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as z:
        z.writestr(name, payload)
    return buffer.getvalue()


@pytest.fixture
def decompress_limits(monkeypatch):
    """Every output limit the deflate decoder is asked for."""
    limits: list[int] = []
    real = zipfile._get_decompressor

    class Recording:
        def __init__(self, inner):
            self._inner = inner

        def decompress(self, data, max_length=0):
            limits.append(max_length)
            return self._inner.decompress(data, max_length)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    def wrapped(compress_type):
        inner = real(compress_type)
        return Recording(inner) if compress_type == zipfile.ZIP_DEFLATED else inner

    monkeypatch.setattr(zipfile, "_get_decompressor", wrapped)
    return limits


def test_a_lying_header_passes_the_declared_check_but_is_read_in_bounded_chunks(
    decompress_limits,
):
    bomb = _lying_zip("manifest.json", b"\0" * (8 * 1024 * 1024), declared=42)
    z = zipfile.ZipFile(io.BytesIO(bomb))
    portable.validate_archive_sizes(z)  # the header says 42 bytes, so this cannot catch it
    with pytest.raises(zipfile.BadZipFile):  # the 42 bytes it claims fail their CRC
        portable.read_archive_member(z, "manifest.json")
    assert decompress_limits, "the member was never decoded"
    # One bounded chunk at a time, never the 2 GiB z.read() asks for.
    assert all(0 < limit <= 64 * 1024 for limit in decompress_limits), decompress_limits


def test_z_read_is_what_the_bounded_reader_replaces(decompress_limits):
    """The finding itself: z.read() asks the decoder for up to 2 GiB in one call."""
    z = zipfile.ZipFile(io.BytesIO(_lying_zip("m.json", b"\0" * 1024, declared=42)))
    with pytest.raises(zipfile.BadZipFile):
        z.read("m.json")
    assert max(decompress_limits) >= 2**31 - 1


def test_no_import_path_calls_z_read_on_an_uploaded_archive():
    import inspect

    for module in (portable, archive_import):
        source = inspect.getsource(module)
        assert "z.read(" not in source, f"{module.__name__} reads a whole member at once"


def test_the_bytes_actually_decoded_are_counted_against_the_cap(monkeypatch):
    monkeypatch.setattr(get_settings(), "max_archive_mb", 1 / 16)  # 64 KiB
    z = zipfile.ZipFile(io.BytesIO(_zip("data/x.json", b"[" + b" " * 200_000 + b"]", 8)))
    with pytest.raises(ValueError, match="too large when decompressed"):
        portable.read_archive_member(z, "data/x.json")


@pytest.mark.parametrize("compression", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_only_stored_and_deflated_members_are_accepted(compression):
    archive = _zip(
        "manifest.json", json.dumps({"format": "dossiermd.archive"}).encode(), compression
    )
    z = zipfile.ZipFile(io.BytesIO(archive))
    with pytest.raises(ValueError, match="unsupported compression"):
        portable.validate_archive_sizes(z)
    with pytest.raises(ValueError, match="unsupported compression"):
        portable.read_archive_member(z, "manifest.json")


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_stored_and_deflated_members_still_read(compression):
    payload = json.dumps({"format": "dossiermd.archive"}).encode()
    z = zipfile.ZipFile(io.BytesIO(_zip("manifest.json", payload, compression)))
    portable.validate_archive_sizes(z)
    assert portable.read_archive_member(z, "manifest.json") == payload


@pytest.mark.asyncio
async def test_prepare_refuses_a_bzip2_archive_before_reading_it():
    archive = _zip("manifest.json", b"{}", zipfile.ZIP_BZIP2)
    with pytest.raises(ValueError, match="unsupported compression"):
        await portable.prepare_portable_import(archive, scanner=None, family_id=None)  # type: ignore[arg-type]


def test_the_capacity_check_refuses_a_bzip2_members_file():
    z = zipfile.ZipFile(io.BytesIO(_zip("data/members.json", b"[]", zipfile.ZIP_BZIP2)))
    with pytest.raises(HTTPException) as refused:
        archive_import.prepare_archive_capacity(z)
    assert refused.value.status_code == 422


def test_the_capacity_check_reads_a_lying_members_file_in_chunks(decompress_limits):
    payload = b"[" + b"{}," * 1_000_000 + b"{}]"
    z = zipfile.ZipFile(io.BytesIO(_lying_zip("data/members.json", payload, declared=42)))
    assert archive_import.prepare_archive_capacity(z).incoming_members == 0
    assert all(0 < limit <= 64 * 1024 for limit in decompress_limits)
    assert zlib  # deflate is what the archive writer uses
