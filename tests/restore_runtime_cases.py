"""Production-cap hostile corpora, streamed to disk before resource measurement."""

import io
import json
import struct
import tempfile
import uuid
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from typing import BinaryIO

from tests.backup_inventory_cases import blob_name, decoded_chunks, zip_fixture
from tests.restore_helpers import split_manifest


@dataclass(frozen=True)
class AdversarialRestoreCase:
    name: str
    source_factory: Callable[[], BinaryIO]
    expected_code: str


def minimal_manifest(document_sizes=()):
    family = str(uuid.UUID(int=900000))
    member = str(uuid.UUID(int=900001))
    import base64

    return {
        "format": "dossiermd.backup.v4",
        "encrypted": True,
        "family": {"id": family, "name": "Synthetic runtime fixture"},
        "key": {
            "custody_mode": "tno_v3",
            "key_epoch": 1,
            "strict_tno": True,
            "pub_vault": base64.b64encode(b"p" * 1216).decode(),
            "pub_vault_sig": base64.b64encode(b"g" * 64).decode(),
            "pub_vault_private": base64.b64encode(b"q" * 1216).decode(),
            "pub_vault_private_sig": base64.b64encode(b"h" * 64).decode(),
            "recovery_salt": base64.b64encode(b"s" * 16).decode(),
            "recovery_wrapped_dek": base64.b64encode(b"\x04" + b"w" * 172).decode(),
        },
        "tables": {
            "family_members": [{"id": member, "family_id": family, "display_name": "Synthetic"}],
            "documents": [
                {
                    "id": str(uuid.UUID(int=i + 1)),
                    "family_id": family,
                    "member_id": member,
                    "filename": "synthetic.bin",
                    "content_type": "application/octet-stream",
                    "size_bytes": size,
                    "document_type": "other",
                    "content_path": blob_name(i + 1),
                }
                for i, size in enumerate(document_sizes)
            ],
        },
    }


def large_zip(sizes=(), *, manifest_size=None, forged=False):
    source = tempfile.TemporaryFile()
    header, tables = split_manifest(minimal_manifest(sizes))
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        with archive.open("manifest.json", "w", force_zip64=True) as entry:
            if manifest_size is None:
                entry.write(json.dumps(header).encode())
            else:
                for chunk in decoded_chunks(manifest_size):
                    entry.write(chunk)
        for table, rows in tables.items():
            if manifest_size is None and rows:
                lines = "".join(json.dumps(row) + "\n" for row in rows)
                archive.writestr(f"tables/{table}.jsonl", lines)
        for i, size in enumerate(sizes):
            with archive.open(blob_name(i + 1), "w", force_zip64=True) as entry:
                for chunk in decoded_chunks(size):
                    entry.write(chunk)
    if forged:
        # Change declared uncompressed lengths only; preserve full compressed data
        # so it is the real inflation guard that must stop the late member.
        with zipfile.ZipFile(source) as archive:
            info = archive.infolist()[-1]
            local = info.header_offset
            central = archive.start_dir
            for _prior in archive.infolist()[:-1]:
                source.seek(central + 28)
                nl, el, cl = struct.unpack("<HHH", source.read(6))
                central += 46 + nl + el + cl
        source.seek(central + 24)
        source.write(struct.pack("<I", 1))
        source.seek(local + 28)
        extra_len = struct.unpack("<H", source.read(2))[0]
        source.seek(local + 26)
        name_len = struct.unpack("<H", source.read(2))[0]
        if extra_len:
            source.seek(local + 30 + name_len + 4)
            source.write(struct.pack("<Q", 1))
        else:
            source.seek(local + 22)
            source.write(struct.pack("<I", 1))
    source.seek(0)
    return source


ADVERSARIAL_RESTORE_CASES = (
    AdversarialRestoreCase(
        "compressed-manifest-over-1MiB",
        lambda: large_zip(manifest_size=1048577),
        "input_limit_exceeded",
    ),
    AdversarialRestoreCase(
        "forged-manifest-over-1MiB",
        lambda: large_zip(manifest_size=1048577, forged=True),
        "input_limit_exceeded",
    ),
    AdversarialRestoreCase(
        "duplicate-manifest", lambda: zip_fixture([("manifest.json", b"{}")] * 2), "invalid_backup"
    ),
    AdversarialRestoreCase(
        "traversal",
        lambda: zip_fixture([("manifest.json", b"{}"), ("../x", b"x")]),
        "invalid_backup",
    ),
    AdversarialRestoreCase(
        "directory-100001",
        lambda: zip_fixture(
            [("manifest.json", b"{}"), *((blob_name(i), b"") for i in range(1, 100001))]
        ),
        "input_limit_exceeded",
    ),
    AdversarialRestoreCase(
        "forged-deflate-over-256MiB",
        lambda: large_zip([268435457], forged=True),
        "input_limit_exceeded",
    ),
    AdversarialRestoreCase(
        "json-depth-65",
        lambda: zip_fixture([("manifest.json", b'{"x":' * 65 + b"0" + b"}" * 65)]),
        "input_limit_exceeded",
    ),
    AdversarialRestoreCase(
        "flat-json-over-1MiB", lambda: large_flat_json(), "input_limit_exceeded"
    ),
    AdversarialRestoreCase("row-over-64MiB", lambda: large_row(), "input_limit_exceeded"),
    AdversarialRestoreCase(
        "json-not-zip", lambda: io.BytesIO(b'{"format":"dossiermd.backup.v1"}'), "invalid_backup"
    ),
    AdversarialRestoreCase(
        "late-forged-blob",
        lambda: large_zip([1048576, 268435457], forged=True),
        "input_limit_exceeded",
    ),
    # Prior members match their declarations. Only the LAST member understates
    # its size; its actual 256 MiB is within the member cap, and the shared
    # actual aggregate crosses 10 GiB before its final length check can run.
    AdversarialRestoreCase(
        "aggregate-streamed-over-10GiB",
        lambda: large_zip([268435456] * 40, forged=True),
        "input_limit_exceeded",
    ),
    AdversarialRestoreCase(
        "aggregate-declared-over-10GiB",
        lambda: large_zip([268435456] * 40 + [1]),
        "input_limit_exceeded",
    ),
    # The parent alone refuses this one, while the child still has megabytes to send.
    AdversarialRestoreCase("repeated-row", lambda: repeated_row(), "invalid_backup"),
)


def large_row():
    """One line of a table that never ends within the limit for a row."""
    source = tempfile.TemporaryFile()
    header, _ = split_manifest(minimal_manifest())
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(header))
        with archive.open("tables/family_members.jsonl", "w", force_zip64=True) as entry:
            entry.write(b'{"id":"')
            for _ in range(1025):
                entry.write(b"a" * 65536)
    source.seek(0)
    return source


def repeated_row():
    source = tempfile.TemporaryFile()
    header, tables = split_manifest(minimal_manifest())
    line = json.dumps(tables["family_members"][0]) + "\n"
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(header))
        archive.writestr("tables/family_members.jsonl", line * 200000)
    source.seek(0)
    return source


def large_flat_json():
    source = tempfile.TemporaryFile()
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as archive:
        with archive.open("manifest.json", "w", force_zip64=True) as entry:
            entry.write(b'{"x":[')
            for _ in range(1024):
                entry.write(b"0," * 32768)
            entry.write(b"0]}")
    source.seek(0)
    return source
