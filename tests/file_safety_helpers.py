"""Synthetic file-safety corpus; clocks and identities are shared with client goldens."""

from __future__ import annotations

import io
import json
import zipfile
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest_asyncio

from tests.archive_helpers import archive_manifest

FIXTURE_NOW_ISO = "2026-10-16T12:00:00Z"
FIXTURE_NOW = datetime(2026, 10, 16, 12, 0, 0, 0, tzinfo=UTC)
PHOTO_A_VERSION = FIXTURE_NOW
PHOTO_B_VERSION = FIXTURE_NOW + timedelta(seconds=1)
ARCHIVE_CREATED_AT = FIXTURE_NOW
FIXTURE_FILE_POLICY_VERSION = 1
ZIP_FIXTURE_TIMESTAMP = (2026, 10, 16, 12, 0, 0)
FILE_ID = UUID("00000000-0000-0000-0000-000000000024")
CORPUS = Path(__file__).parent / "fixtures" / "file_safety"
SVG_WITH_SCRIPT = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(\'FS_EXEC\')"></svg>'


def fixture_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, data in files.items():
            archive.writestr(zipfile.ZipInfo(name, ZIP_FIXTURE_TIMESTAMP), data)
    return buf.getvalue()


def fixture_mail(filename: str, content_type: str, data: bytes) -> bytes:
    from email.message import EmailMessage
    from email.utils import format_datetime

    message = EmailMessage()
    message["From"] = "maya@mail.example"
    message["To"] = "synthetic@in.test"
    message["Subject"] = "Synthetic file safety control"
    message["Date"] = format_datetime(FIXTURE_NOW)
    message["Message-ID"] = "<file-safety-24@example.com>"
    message.set_content("Synthetic attachment")
    maintype, subtype = content_type.split("/", 1)
    message.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    message.set_boundary("file-safety-24")
    return message.as_bytes()


def fixture_pdf(*, actions: bool = False) -> bytes:
    """Small valid single-page PDF, with fixed creation metadata and optional JS actions."""
    action = b" /OpenAction 6 0 R /AA << /WC 6 0 R >>" if actions else b""
    stream = b"BT /F1 12 Tf 20 40 Td (Synthetic file safety control) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R" + action + b" >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 100] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /S /JavaScript /JS (app.alert\\(\\'FS_EXEC\\'\\)) >>",
        b"<< /CreationDate (D:20261016120000Z) /ModDate (D:20261016120000Z) >>",
    ]
    out = bytearray(b"%PDF-1.7\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    start = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        out.extend(f"{offset:010} 00000 n \n".encode())
    out.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R /Info 7 0 R >>\nstartxref\n{start}\n%%EOF\n".encode()
    )
    return bytes(out)


def load_goldens() -> list[dict[str, str | None]]:
    return json.loads((CORPUS / "goldens.json").read_text())


def portable_file(filename: str, content_type: str, data: bytes, *, photo: bool = False) -> bytes:
    """An old archive claiming a clean verdict; import must make its own decision."""
    member = {"id": str(UUID(int=25)), "display_name": "Synthetic person"}
    files = {}
    documents = []
    if photo:
        member.update(
            photo_path="photos/control.png",
            photo_content_type=content_type,
            photo_scan_status="clean",
        )
        files["photos/control.png"] = data
    else:
        documents.append(
            {
                "id": str(FILE_ID),
                "member_id": member["id"],
                "filename": filename,
                "content_type": content_type,
                "file_path": "documents/control.bin",
                "document_type": "other",
                "scan_status": "clean",
                "size_bytes": len(data),
            }
        )
        files["documents/control.bin"] = data
    return fixture_zip(
        {
            "manifest.json": json.dumps(
                archive_manifest(UUID(int=26), created_at=FIXTURE_NOW_ISO)
            ).encode(),
            "data/members.json": json.dumps([member]).encode(),
            "data/documents.json": json.dumps(documents).encode(),
            **files,
        }
    )


class FileWorld:
    def __init__(self, client, token, family, member, monkeypatch, tmp_path):
        self.client, self.token, self.family, self.member = client, token, family, member
        self.monkeypatch, self.tmp_path = monkeypatch, tmp_path

    async def store(self, via, filename, content_type, data):
        from sqlalchemy import select

        import app.db as db
        from app.config import get_settings
        from app.models.document import Document, DocumentType, ScanStatus
        from app.security.principal import Principal
        from app.security.tno_metadata import hydrate_document_names
        from app.services.documents import UploadedFile, store_documents
        from tests.test_malware_scan import _auth, _upload

        if via == "inbox":
            from tests.test_inbox_filing import _documents, _file, _ready

            ctx, msg = await _ready(
                self.client,
                self.monkeypatch,
                "file-safety-inbox@example.com",
                fixture_mail("files.zip", "application/zip", fixture_zip({filename: data})),
            )
            response = await _file(self.client, ctx, msg, keep_email=False, private=True)
            response.raise_for_status()
            [doc] = await _documents(response.json()["document_ids"])
            return doc
        if via == "direct":
            async with db.SessionLocal() as session:
                [doc] = await store_documents(
                    session,
                    family_id=UUID(self.family),
                    member_id=UUID(self.member),
                    files=[UploadedFile(filename, content_type, data)],
                    document_type=DocumentType.other,
                    document_date=None,
                    exclude_from_processing=False,
                    principal=Principal.worker("fixture"),
                    scan_status=ScanStatus.not_scanned,
                )
                await session.commit()
                return doc
        if via in {"archive", "cli"}:
            archive = portable_file(filename, content_type, data)
            if via == "archive":
                self.monkeypatch.setattr(get_settings(), "archive_import_enabled", True)
                response = await self.client.post(
                    f"/families/{self.family}/archive/import",
                    files={"file": ("archive.zip", archive, "application/zip")},
                    headers=_auth(self.token),
                )
                assert response.status_code == 200, response.text
            else:
                from app import cli
                from tests.cli_queue import use_cli_queue
                from tests.device_transport import open_families_on_the_server

                use_cli_queue(self.monkeypatch)
                open_families_on_the_server(self.monkeypatch.setattr)
                self.monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
                path = self.tmp_path / "archive.zip"
                path.write_bytes(archive)
                await cli._import_archive(
                    cli.build_parser().parse_args(
                        [
                            "import-archive",
                            "--family",
                            self.family,
                            "--in",
                            str(path),
                            # An archive that creates people names a real login.
                            "--actor-email",
                            "file-safety@example.com",
                        ]
                    )
                )
            async with db.SessionLocal() as session:
                doc = (
                    await session.scalars(
                        select(Document).where(Document.family_id == UUID(self.family))
                    )
                ).one()
                await hydrate_document_names(session, doc.family_id, [doc])
                return doc
        if via == "pat":
            minted = await self.client.post(
                "/me/api-tokens",
                json={
                    "name": "synthetic",
                    "scopes": ["documents:write"],
                    "current_password": "correct horse battery staple",
                },
                headers=_auth(self.token),
            )
            assert minted.status_code == 201, minted.text
            response = await self.client.post(
                "/api/v1/documents",
                data={"member_id": self.member},
                files={"file": (filename, data, content_type)},
                headers=_auth(minted.json()["token"]),
            )
        elif via == "collection":
            response = await self.client.post(
                f"/families/{self.family}/collections",
                data={"member_id": self.member, "name": "Synthetic collection"},
                files=[("files", (filename, data, content_type))],
                headers=_auth(self.token),
            )
        else:
            if via == "zip":
                data, filename, content_type = (
                    fixture_zip({filename: data}),
                    "files.zip",
                    "application/zip",
                )
            response = await _upload(
                self.client, self.token, self.family, self.member, filename, data, content_type
            )
        assert response.status_code == 201, response.text
        rows = response.json()["documents"] if via == "collection" else response.json()
        if isinstance(rows, dict):
            rows = [rows]
        async with db.SessionLocal() as session:
            doc = await session.get(Document, UUID(rows[0]["id"]))
            await hydrate_document_names(session, doc.family_id, [doc])
            return doc

    async def decrypt_original(self, file_id):
        import app.db as db
        from app.models.document import Document
        from app.security.principal import Principal

        async with db.SessionLocal() as session:
            return await read_stored_file(
                session, await session.get(Document, file_id), Principal.worker("fixture")
            )


async def read_stored_file(session, row, principal, *, kind="document"):
    """Exercise the production snapshot seam when asserting stored byte preservation."""
    from app.services.file_snapshot import capture_servable_file, decrypt_file_snapshot

    await session.flush()
    snapshot = await capture_servable_file(
        session, family_id=row.family_id, file_id=row.id, kind=kind
    )
    return (await decrypt_file_snapshot(session, snapshot, principal)).data


@contextmanager
def fixed_file_environment(monkeypatch, *, base=0x1000):
    import itertools
    from functools import partial
    from types import SimpleNamespace

    from sqlalchemy import event, inspect
    from sqlalchemy.orm import Session

    from app.api import data as data_api
    from app.export import portable
    from app.models.base import Timestamps
    from app.services import file_scan

    ids = itertools.count(base)

    def stamp_rows(session, *_args):
        for row in session.new:
            if isinstance(row, Timestamps):
                row.created_at = row.updated_at = FIXTURE_NOW
                if hasattr(row, "id") and row.id is None:
                    row.id = UUID(int=next(ids))
        for row in session.dirty:
            if isinstance(row, Timestamps) and not inspect(row).attrs.updated_at.history.added:
                row.updated_at = FIXTURE_NOW

    class FixedZipFile(zipfile.ZipFile):
        def _name(self, name):
            if isinstance(name, str):
                name = zipfile.ZipInfo(name, ZIP_FIXTURE_TIMESTAMP)
                name.compress_type = self.compression
            return name

        def writestr(self, name, data, *args, **kwargs):
            return super().writestr(self._name(name), data, *args, **kwargs)

        def open(self, name, mode="r", *args, **kwargs):
            return super().open(self._name(name) if mode == "w" else name, mode, *args, **kwargs)

    monkeypatch.setattr(
        portable, "uuid", SimpleNamespace(UUID=UUID, uuid4=lambda: UUID(int=next(ids)))
    )
    monkeypatch.setattr(
        portable, "zipfile", SimpleNamespace(**{**vars(zipfile), "ZipFile": FixedZipFile})
    )
    # The archive's write-mode ZipFile is now opened by the admitted async sink.
    from app.services import zip_build

    monkeypatch.setattr(
        zip_build, "zipfile", SimpleNamespace(**{**vars(zipfile), "ZipFile": FixedZipFile})
    )
    monkeypatch.setattr(
        data_api,
        "build_portable_archive",
        partial(portable.build_portable_archive, now=ARCHIVE_CREATED_AT),
    )
    monkeypatch.setattr(file_scan, "INLINE_SCAN", False)
    event.listen(Session, "before_flush", stamp_rows)
    try:
        yield ids
    finally:
        event.remove(Session, "before_flush", stamp_rows)


@pytest_asyncio.fixture
async def file_world(client, monkeypatch, tmp_path):
    from tests.test_malware_scan import _ctx

    with fixed_file_environment(monkeypatch):
        token, family, member = await _ctx(client, "file-safety@example.com")
        yield FileWorld(client, token, family, member, monkeypatch, tmp_path)


def preview_input(case: str) -> bytes:
    """Deterministic real decoder inputs; only watchdog measurements use live clocks."""
    import io
    import struct
    import zlib

    from PIL import Image

    if case.startswith("image_"):
        if case == "image_bomb":
            raw = bytearray((CORPUS / "control.png").read_bytes())
            raw[16:24] = struct.pack(">II", 5001, 5000)
            raw[29:33] = struct.pack(">I", zlib.crc32(raw[12:29]))
            return bytes(raw)
        size = (5000, 5000) if case == "image_near_limit" else (40, 20)
        picture = Image.new("RGB", size, (80, 100, 120))
        exif = Image.Exif()
        exif[0x0112] = 6
        exif[0x9003] = "2026:10:16 12:00:00"
        out = io.BytesIO()
        picture.save(out, format="JPEG", exif=exif)
        return out.getvalue()
    from pydicom import dcmread, dcmwrite

    from tests.dicom_fixture import build_slice

    ds = dcmread(io.BytesIO(build_slice(8, 8, 0, 1)))
    ds.StudyDate = "20261016"
    ds.StudyTime = "120000"
    ds.SOPInstanceUID = "1.2.826.0.1.3680043.10.20261016.24"
    ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
    ds.BitsAllocated = ds.BitsStored = 8
    ds.HighBit = 7
    ds.PixelRepresentation = 0
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.Rows = ds.Columns = 8
    ds.PixelData = bytes(range(64))
    if case == "dicom_bomb":
        ds.Rows, ds.Columns = 5001, 5000
    elif case == "dicom_samples":
        ds.SamplesPerPixel = 4
    elif case == "dicom_zero":
        ds.Rows = 0
    elif case == "dicom_near_limit":
        ds.Rows = ds.Columns = 5000
        ds.PixelData = b"\x80" * 25_000_000
    elif case == "dicom_multiframe":
        ds.NumberOfFrames = 2
        ds.PixelData = bytes(range(64)) + b"\xff" * 64
    elif case == "dicom_mono1":
        ds.PhotometricInterpretation = "MONOCHROME1"
    elif case == "dicom_color":
        ds.SamplesPerPixel = 3
        ds.PlanarConfiguration = 0
        ds.PhotometricInterpretation = "RGB"
        ds.PixelData = b"\x20\x40\x60" * 64
    out = io.BytesIO()
    dcmwrite(out, ds, enforce_file_format=True)
    return out.getvalue()
