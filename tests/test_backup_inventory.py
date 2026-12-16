"""Refuse forged containers before expansion, recovery or destination access."""

import io
import json
import stat
import struct
import zipfile
from dataclasses import replace

import pytest

from app.backup.inventory import inventory_zip, iter_decoded_member, read_bounded_json
from app.backup.limits import BackupLimits, BackupValidationError, DecodeBudget
from tests.backup_inventory_cases import blob_name, decoded_chunks, patch_sizes, zip_fixture


def decode(source, limits=BackupLimits()):
    inventory = inventory_zip(source, limits)
    budget = DecodeBudget(limits.max_decoded_bytes)
    return {
        entry.name: b"".join(iter_decoded_member(source, entry, budget))
        for entry in inventory.entries
    }


def test_production_backup_limits_are_fixed():
    limits = BackupLimits()
    assert (
        limits.max_members,
        limits.max_manifest_bytes,
        limits.max_member_bytes,
        limits.max_decoded_bytes,
        limits.max_json_depth,
        limits.max_legacy_bytes,
        limits.max_frame_bytes,
    ) == (100000, 67108864, 268435456, 10737418240, 64, 67108864, 1048576)


@pytest.mark.parametrize("size", [67108863, 67108864])
def test_manifest_counter_accepts_through_exact_limit(size):
    budget = DecodeBudget(67108864)
    for chunk in decoded_chunks(size):
        budget.consume(len(chunk))
    assert budget.used == size


def test_actual_bytes_crossing_limit_are_refused_before_write():
    budget = DecodeBudget(10737418240)
    budget.consume(10737418240)
    with pytest.raises(BackupValidationError, match="input_limit_exceeded"):
        budget.consume(1)
    assert budget.used == 10737418240


@pytest.mark.parametrize("depth", [63, 64, 65])
def test_json_depth_before_expansion(depth):
    raw = b'{"x":' * depth + b"0" + b"}" * depth
    if depth <= 64:
        assert read_bounded_json([raw], max_bytes=67108864, max_depth=64)
    else:
        with pytest.raises(BackupValidationError, match="input_limit_exceeded"):
            read_bounded_json([raw], max_bytes=67108864, max_depth=64)


@pytest.mark.parametrize(
    "raw",
    [
        b'{"a":1,"a":2}',
        b'{"a":NaN}',
        b'{"a":1e999}',
        b"{}{}",
        b"[]",
        b'{"x":"\xff"}',
        b'{"a":}',
        b'{"x":true false}',
    ],
)
def test_json_rejects_ambiguous_or_invalid_values(raw):
    with pytest.raises(BackupValidationError):
        read_bounded_json([raw], max_bytes=1024, max_depth=64)


def test_json_strings_are_not_depth_or_token_syntax():
    raw = json.dumps({"s": '{[\\"}]]' * 100, "x": [1, 2]}).encode()
    assert read_bounded_json(
        (raw[i : i + 1] for i in range(len(raw))), max_bytes=4096, max_depth=2
    )["x"] == [1, 2]


@pytest.mark.parametrize("size", [31, 32, 33])
def test_json_byte_limit(size):
    raw = b'{"x":"' + b"a" * (size - 8) + b'"}'
    if size <= 32:
        assert read_bounded_json([raw], max_bytes=32, max_depth=64)
    else:
        with pytest.raises(BackupValidationError, match="input_limit_exceeded"):
            read_bounded_json([raw], max_bytes=32, max_depth=64)


@pytest.mark.parametrize("codec", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_inventory_and_streaming_positive(codec):
    source = zip_fixture(
        [("manifest.json", b"{}"), (blob_name(), b"ciphertext")], compression=codec
    )
    assert decode(source) == {"manifest.json": b"{}", blob_name(): b"ciphertext"}


@pytest.mark.parametrize(
    "mode", [stat.S_IFLNK, stat.S_IFCHR, stat.S_IFBLK, stat.S_IFDIR, stat.S_IFIFO, stat.S_IFSOCK]
)
@pytest.mark.parametrize("creator", [0, 3])
def test_inventory_rejects_nonregular_external_attributes_before_payload(mode, creator):
    def patch(raw):
        central = raw.index(b"PK\x01\x02")
        struct.pack_into("<H", raw, central + 4, (creator << 8) | 20)
        struct.pack_into("<I", raw, central + 38, (mode | 0o600) << 16)

    source = zip_fixture([("manifest.json", b"{}")], header_patch=patch)
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        inventory_zip(source, BackupLimits())


@pytest.mark.parametrize("attributes", [0x10, 0x08, 0x40, 0x400])
def test_inventory_rejects_dos_nonregular_entry_with_data(attributes):
    def patch(raw):
        central = raw.index(b"PK\x01\x02")
        struct.pack_into("<I", raw, central + 38, attributes)

    with pytest.raises(BackupValidationError):
        inventory_zip(zip_fixture([("manifest.json", b"{}")], header_patch=patch), BackupLimits())


def test_inventory_rejects_hardlink_style_shared_local_extent():
    def patch(raw):
        central = raw.index(b"PK\x01\x02")
        second = raw.index(b"PK\x01\x02", central + 4)
        struct.pack_into("<I", raw, second + 42, 0)

    with pytest.raises(BackupValidationError):
        inventory_zip(
            zip_fixture([("manifest.json", b"{}"), (blob_name(), b"{}")], header_patch=patch),
            BackupLimits(),
        )


@pytest.mark.parametrize("attrs", [0, 0o600 << 16, (stat.S_IFREG | 0o600) << 16])
def test_inventory_accepts_regular_or_unspecified_file_type(attrs):
    def patch(raw):
        struct.pack_into("<I", raw, raw.index(b"PK\x01\x02") + 38, attrs)

    assert decode(zip_fixture([("manifest.json", b"{}")], header_patch=patch)) == {
        "manifest.json": b"{}"
    }


@pytest.mark.parametrize(
    "names",
    [
        [],
        ["manifest.json"] * 2,
        ["other.json"],
        ["manifest.json", "../x"],
        ["manifest.json", "/x"],
        ["manifest.json", "C:/x"],
        ["manifest.json", "documents\\x.bin"],
        ["manifest.json", "documents/"],
        ["manifest.json", "documents/00000000-0000-0000-0000-00000000000A.bin"],
        ["manifest.json", blob_name(), blob_name()],
    ],
)
def test_inventory_refuses_names_and_duplicates(names):
    with pytest.raises(BackupValidationError):
        inventory_zip(zip_fixture([(name, b"{}") for name in names]), BackupLimits())


@pytest.mark.parametrize("codec", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_inventory_refuses_unsupported_codec(codec):
    with pytest.raises(BackupValidationError):
        inventory_zip(zip_fixture([("manifest.json", b"{}")], compression=codec), BackupLimits())


@pytest.mark.parametrize("count", [9, 10, 11, 100000, 100001])
def test_real_directory_count_limits_including_zip64_sentinel(count):
    cap = 10 if count < 100 else 100000
    source = zip_fixture(
        [("manifest.json", b"{}"), *((blob_name(i), b"") for i in range(1, count))],
        compression=zipfile.ZIP_STORED,
    )
    if count <= cap:
        assert len(inventory_zip(source, replace(BackupLimits(), max_members=cap)).entries) == count
    else:
        with pytest.raises(BackupValidationError, match="input_limit_exceeded"):
            inventory_zip(source, replace(BackupLimits(), max_members=cap))


@pytest.mark.parametrize(
    "field,cap", [("max_manifest_bytes", 32), ("max_member_bytes", 32), ("max_decoded_bytes", 34)]
)
@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_declared_and_actual_caps(field, cap, delta):
    size = cap + delta - (2 if field == "max_decoded_bytes" else 0)
    name = "manifest.json" if field == "max_manifest_bytes" else blob_name()
    entries = [(name, b"x" * size)]
    if name != "manifest.json":
        entries.insert(0, ("manifest.json", b"{}"))
    limits = replace(BackupLimits(), **{field: cap})
    source = zip_fixture(entries)
    if delta <= 0:
        decode(source, limits)
    else:
        with pytest.raises(BackupValidationError, match="input_limit_exceeded"):
            decode(source, limits)


@pytest.mark.parametrize(
    "mutation",
    [
        "false_decoded",
        "false_compressed",
        "crc",
        "encrypted",
        "local_name",
        "nul",
        "overlap",
        "truncate",
    ],
)
def test_forged_metadata_or_invalid_stream_is_refused(mutation):
    def patch(raw):
        central = raw.index(b"PK\x01\x02")
        if mutation == "false_decoded":
            patch_sizes(raw, decoded=2)
        elif mutation == "false_compressed":
            patch_sizes(raw, compressed=1)
        elif mutation == "crc":
            struct.pack_into("<I", raw, 14, 0)
            struct.pack_into("<I", raw, central + 16, 0)
        elif mutation == "encrypted":
            struct.pack_into("<H", raw, 6, 1)
            struct.pack_into("<H", raw, central + 8, 1)
        elif mutation == "local_name":
            raw[30] = ord("X")
        elif mutation == "nul":
            raw[30] = 0
            raw[central + 46] = 0
        elif mutation == "overlap":
            struct.pack_into("<I", raw, central + 20, len(raw))
        elif mutation == "truncate":
            del raw[-10:]

    with pytest.raises(BackupValidationError):
        decode(zip_fixture([("manifest.json", b"x" * 4096)], header_patch=patch))


def test_actual_expansion_cannot_hide_behind_declared_size():
    source = zip_fixture(
        [("manifest.json", b"x" * 1024)], header_patch=lambda raw: patch_sizes(raw, decoded=2)
    )
    inventory = inventory_zip(source, replace(BackupLimits(), max_manifest_bytes=32))
    with pytest.raises(BackupValidationError, match="input_limit_exceeded"):
        list(iter_decoded_member(source, inventory.entries[0], DecodeBudget(2048)))


def test_inventory_does_not_read_member_payload():
    source = zip_fixture([("manifest.json", b"x" * 4096)], compression=zipfile.ZIP_STORED)

    class Tracked(io.BytesIO):
        def read(self, size=-1):
            assert size >= 0
            start = self.tell()
            assert not (43 <= start < 4139), "payload read before inventory admission"
            return super().read(size)

    inventory_zip(Tracked(source.getvalue()), BackupLimits())


def test_actual_aggregate_accounts_failed_member_output():
    source = zip_fixture(
        [("manifest.json", b"x" * 128)], header_patch=lambda raw: patch_sizes(raw, decoded=2)
    )
    entry = inventory_zip(source, BackupLimits()).entries[0]
    budget = DecodeBudget(256)
    with pytest.raises(BackupValidationError):
        list(iter_decoded_member(source, entry, budget))
    assert budget.used == 128


def test_zip64_member_headers_and_data_descriptors():
    class NonSeekable(io.BytesIO):
        def seekable(self):
            return False

        def seek(self, *args):
            raise io.UnsupportedOperation()

    source = NonSeekable()
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as archive:
        with archive.open("manifest.json", "w", force_zip64=True) as member:
            member.write(b"{}")
    assert decode(io.BytesIO(source.getvalue())) == {"manifest.json": b"{}"}


def test_forged_deflate_without_eof_is_not_truncated_success():
    def patch(raw):
        # Change the final deflate block marker without changing either size.
        raw[43] &= 0xFE

    with pytest.raises(BackupValidationError):
        decode(zip_fixture([("manifest.json", b"x" * 100)], header_patch=patch))


def test_dict_adapter_cannot_bypass_depth_before_serialization():
    from app.backup.inventory import check_json_shape

    value = 0
    for _ in range(65):
        value = {"x": value}
    with pytest.raises(BackupValidationError, match="input_limit_exceeded"):
        check_json_shape(value, BackupLimits())


@pytest.mark.parametrize("raw", [b'{"name":"\\ud800"}', b'{"\\udfff":0}'])
def test_json_refuses_unpaired_surrogates_before_database_encoding(raw):
    with pytest.raises(BackupValidationError):
        read_bounded_json([raw], max_bytes=1024, max_depth=64)


@pytest.mark.parametrize("size", [65535, 65536, 65537, 65540, 131073])
def test_deflate_drains_buffered_output_at_chunk_boundary(size):
    source = zip_fixture([("manifest.json", b"x" * size)])
    assert decode(source)["manifest.json"] == b"x" * size


@pytest.mark.parametrize("size", [31, 32, 33, 1000])
def test_legacy_reader_stops_at_limit_plus_one(size):
    from app.backup.inventory import iter_legacy_json

    source = io.BytesIO(b" " * max(0, size - 2) + b"{}")
    limits = replace(BackupLimits(), max_legacy_bytes=32)
    if size <= 32:
        assert read_bounded_json(iter_legacy_json(source, limits), max_bytes=32, max_depth=64) == {}
    else:
        with pytest.raises(BackupValidationError, match="input_limit_exceeded"):
            read_bounded_json(iter_legacy_json(source, limits), max_bytes=32, max_depth=64)
        assert source.tell() == 33


def test_late_forged_member_reaches_actual_aggregate_before_declared_length_check():
    from tests.restore_runtime_cases import large_zip

    with large_zip([4096] * 4, forged=True) as source:
        # Lowered immutable instance only here: production runtime cases use 10 GiB.
        limits = replace(BackupLimits(), max_member_bytes=4096, max_decoded_bytes=16384)
        inventory = inventory_zip(source, limits)
        budget = DecodeBudget(16384)
        accepted_blobs = 0
        with pytest.raises(BackupValidationError, match="input_limit_exceeded"):
            for entry in inventory.entries:
                list(iter_decoded_member(source, entry, budget))
                if entry.name != "manifest.json":
                    accepted_blobs += 1
        assert accepted_blobs == 3
        assert budget.used > 12288


def test_dict_adapter_rejects_non_json_iterators_without_consuming_them():
    from app.backup.inventory import check_json_shape

    def values():
        raise AssertionError("non-JSON generator was consumed")
        yield 1

    with pytest.raises(BackupValidationError):
        check_json_shape({"x": values()}, BackupLimits())
