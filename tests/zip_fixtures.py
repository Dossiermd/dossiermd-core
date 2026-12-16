"""Synthetic ZIP corpus shared by admission and actual-runtime tests."""

import io
import struct
import zipfile
import zlib

import pyzipper


def zip_bytes(files: dict[str, bytes], *, compression: int = zipfile.ZIP_STORED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=compression) as archive:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 10, 16, 12, 0, 0))
            info.compress_type = compression
            archive.writestr(info, data)
    return out.getvalue()


def forge_declared_sizes(raw: bytes, *, size: int, codec: int | None = None) -> bytes:
    result = bytearray(raw)
    end = raw.rfind(b"PK\x05\x06")
    directory = struct.unpack_from("<I", raw, end + 16)[0]
    pos = directory
    while pos < end:
        offset = struct.unpack_from("<I", raw, pos + 42)[0]
        struct.pack_into("<I", result, offset + 22, size)
        struct.pack_into("<I", result, pos + 24, size)
        if codec is not None:
            struct.pack_into("<H", result, offset + 8, codec)
            struct.pack_into("<H", result, pos + 10, codec)
        n, e, c = struct.unpack_from("<HHH", raw, pos + 28)
        pos += 46 + n + e + c
    return bytes(result)


def nested_zip_chain(*, depth: int, compression: int) -> tuple[bytes, bytes]:
    if depth < 1:
        raise ValueError("depth must be positive")
    outer = zip_bytes({"leaf.txt": b"fixed clinical fixture"}, compression=compression)
    inner = outer
    for _ in range(depth):
        inner = outer
        outer = zip_bytes({"inner.zip": inner}, compression=compression)
    return outer, inner


def _local(name: bytes, data: bytes) -> bytes:
    return (
        struct.pack(
            "<4s5H3I2H",
            b"PK\x03\x04",
            20,
            0,
            0,
            0,
            0,
            zlib.crc32(data),
            len(data),
            len(data),
            len(name),
            0,
        )
        + name
        + data
    )


def _central(name: bytes, data: bytes, offset: int) -> bytes:
    return (
        struct.pack(
            "<4s6H3I5H2I",
            b"PK\x01\x02",
            20,
            20,
            0,
            0,
            0,
            0,
            zlib.crc32(data),
            len(data),
            len(data),
            len(name),
            0,
            0,
            0,
            0,
            0,
            offset,
        )
        + name
    )


def overlapping_zip(case: str) -> bytes:
    """Distinct central names with overlapping physical header/data ranges."""
    first, second = b"first.txt", b"second.txt"
    if case == "shared_local_offset":
        payload = b"clinical"
        body = _local(first, payload)
        directory = _central(first, payload, 0) + _central(second, payload, 0)
    elif case == "partial_data_overlap":
        second_data = b"slice"
        payload = b"prefix" + _local(second, second_data) + b"suffix"
        body = _local(first, payload)
        second_offset = 30 + len(first) + len(b"prefix")
        directory = _central(first, payload, 0) + _central(second, second_data, second_offset)
    elif case == "central_directory_alias":
        payload = b"slice"
        body = _local(first, payload) + _local(second, payload)
        directory = _central(first, payload, 0) + _central(
            second, payload, 30 + len(first) + len(payload)
        )
        body = bytearray(body)
        # The first claimed payload extends into the central-directory record.
        claimed = len(body) + 46 - (30 + len(first))
        struct.pack_into("<II", body, 18, claimed, claimed)
        directory = bytearray(directory)
        struct.pack_into("<II", directory, 20, claimed, claimed)
    else:
        raise ValueError("unknown overlap case")
    return (
        bytes(body)
        + bytes(directory)
        + struct.pack(
            "<4s4H2IH",
            b"PK\x05\x06",
            0,
            0,
            2,
            2,
            len(directory),
            len(body),
            0,
        )
    )


def aes_zip(*, compression=zipfile.ZIP_STORED, version=1):
    out = io.BytesIO()
    with pyzipper.AESZipFile(
        out, "w", compression=compression, encryption=pyzipper.WZ_AES
    ) as archive:
        archive.setpassword(b"clinical-password")
        archive.setencryption(pyzipper.WZ_AES, nbits=256, force_wz_aes_version=version)
        info = archive.zipinfo_cls("scan.txt", date_time=(2026, 10, 16, 12, 0, 0))
        info.compress_type = compression
        archive.writestr(info, b"clinical result" * 100)
    return out.getvalue()


def zipcrypto_zip(*, compression=zipfile.ZIP_STORED):
    payload = b"clinical result" * 50
    crc = zlib.crc32(payload)
    if compression == zipfile.ZIP_DEFLATED:
        compressor = zlib.compressobj(wbits=-15)
        compressed = compressor.compress(payload) + compressor.flush()
    else:
        compressed = payload
    # Reuse pyzipper's key update primitives to make a deterministic traditional ZIP.
    # Construct with a known header generated using the public PKWARE equations.
    keys = [305419896, 591751049, 878082192]
    from pyzipper.zipfile import _gen_crc

    table = list(map(_gen_crc, range(256)))

    def update(c):
        keys[0] = (keys[0] >> 8) ^ table[(keys[0] ^ c) & 255]
        keys[1] = ((keys[1] + (keys[0] & 255)) * 134775813 + 1) & 0xFFFFFFFF
        c = keys[1] >> 24
        keys[2] = (keys[2] >> 8) ^ table[(keys[2] ^ c) & 255]

    for c in b"clinical-password":
        update(c)
    encrypted = bytearray()
    for c in b"fixedheader" + bytes([crc >> 24]) + compressed:
        k = keys[2] | 2
        encrypted.append(c ^ ((k * (k ^ 1)) >> 8) & 255)
        update(c)
    raw = bytearray(zip_bytes({"scan.txt": bytes(encrypted)}))
    central = struct.unpack_from("<I", raw, len(raw) - 6)[0]
    for offset in (6, central + 8):
        struct.pack_into("<H", raw, offset, 1)
    for offset in (8, central + 10):
        struct.pack_into("<H", raw, offset, compression)
    struct.pack_into("<I", raw, 14, crc)
    struct.pack_into("<I", raw, 22, len(payload))
    struct.pack_into("<I", raw, central + 16, crc)
    struct.pack_into("<I", raw, central + 24, len(payload))
    return bytes(raw), payload


def adversarial_zip(case: str) -> bytes:
    """Identical adversaries for unit admission and measured broker requests."""
    if case == "forged_stored":
        return forge_declared_sizes(zip_bytes({"scan.txt": b"x" * 1024**2}), size=1)
    if case == "forged_deflate":
        return forge_declared_sizes(
            zip_bytes({"scan.txt": b"x" * (25 * 1024**2 + 1)}, compression=zipfile.ZIP_DEFLATED),
            size=1,
        )
    if case in ("bzip2", "lzma", "unknown_codec"):
        codec = {"bzip2": zipfile.ZIP_BZIP2, "lzma": zipfile.ZIP_LZMA, "unknown_codec": 93}[case]
        return forge_declared_sizes(
            zip_bytes({"scan.txt": b"clinical result"}, compression=codec if codec != 93 else 0),
            size=1,
            codec=codec,
        )
    if case in ("aes_bzip2", "aes_lzma"):
        return aes_zip(compression=zipfile.ZIP_BZIP2 if case == "aes_bzip2" else zipfile.ZIP_LZMA)
    if case in ("crc_plain", "crc_aes"):
        raw = bytearray(
            aes_zip() if case == "crc_aes" else zip_bytes({"scan.txt": b"clinical result"})
        )
        central = struct.unpack_from("<I", raw, len(raw) - 6)[0]
        for offset in (14, central + 16):
            struct.pack_into("<I", raw, offset, 123)
        return bytes(raw)
    if case == "crc_zipcrypto":
        raw, _ = zipcrypto_zip()
        damaged = bytearray(raw)
        damaged[30 + len(b"scan.txt") + 12 + 2] ^= 1
        return bytes(damaged)
    if case == "directory_records":
        return zip_bytes({f"folder{i}/": b"" for i in range(4097)})
    if case == "directory_metadata":
        return zip_bytes({"x" * 16000 + str(i) + "/": b"" for i in range(263)})
    if case == "directory_extra":
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            for i in range(65):
                info = zipfile.ZipInfo(f"folder{i}/", date_time=(2026, 10, 16, 12, 0, 0))
                info.extra = struct.pack("<HH", 0xCAFE, 65520) + bytes(65520)
                archive.writestr(info, b"")
        return out.getvalue()
    if case == "zero_entries":
        return zip_bytes({f"scan{i}.txt": b"" for i in range(201)})
    if case == "truncated":
        return zip_bytes({"scan.txt": b"clinical result"})[:-1]
    raise ValueError("unknown adversarial ZIP")
