"""Portable import spools only the files it stores and stops at the decompressed caps."""

import io
import tempfile
import zipfile

import pytest

from app.config import get_settings
from app.export import portable


def _zip(members: dict[str, bytes]) -> zipfile.ZipFile:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name, data)
    buf.seek(0)
    return zipfile.ZipFile(buf)


def test_only_imported_prefixes_are_spooled():
    z = _zip({"documents/a.pdf": b"pdf", "viewer/app.js": b"x" * 4096, "data/m.json": b"[]"})
    with tempfile.TemporaryFile() as spool:
        files = portable._spool_imported_files(z, spool)
        assert list(files) == ["documents/a.pdf"]
        assert spool.tell() == 3


def test_spool_counts_decompressed_bytes_against_the_cap(monkeypatch):
    monkeypatch.setattr(get_settings(), "max_archive_mb", 1)
    z = _zip({"photos/big.jpg": b"\0" * (1024 * 1024 + 1)})
    with tempfile.TemporaryFile() as spool, pytest.raises(ValueError, match="too large"):
        portable._spool_imported_files(z, spool)


def test_too_many_entries_are_refused(monkeypatch):
    monkeypatch.setattr(portable, "ARCHIVE_MAX_MEMBERS", 3)
    z = _zip({f"data/{i}.json": b"[]" for i in range(4)})
    with pytest.raises(ValueError, match="too many entries"):
        portable.validate_archive_sizes(z)
