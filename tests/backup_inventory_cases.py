"""Shared, streamed ZIP mutations for host and actual operator-runtime tests."""

import io
import struct
import uuid
import zipfile


def blob_name(number=1):
    return f"documents/{uuid.UUID(int=number)}.bin"


def zip_fixture(entries, *, compression=zipfile.ZIP_DEFLATED, header_patch=None):
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w", compression=compression, allowZip64=True) as archive:
        for name, data in entries:
            archive.writestr(name, data)
    raw = bytearray(source.getvalue())
    if header_patch:
        header_patch(raw)
    return io.BytesIO(raw)


def patch_sizes(raw, *, decoded=None, compressed=None):
    central = raw.index(b"PK\x01\x02")
    if decoded is not None:
        struct.pack_into("<I", raw, 22, decoded)
        struct.pack_into("<I", raw, central + 24, decoded)
    if compressed is not None:
        struct.pack_into("<I", raw, 18, compressed)
        struct.pack_into("<I", raw, central + 20, compressed)


def decoded_chunks(size, chunk_size=65536):
    chunk = b"x" * chunk_size
    while size:
        length = min(size, chunk_size)
        yield chunk[:length]
        size -= length
