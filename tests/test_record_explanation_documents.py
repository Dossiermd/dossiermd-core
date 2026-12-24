"""Document evidence is stored-text-only and never overstates extraction coverage."""

import io
import json
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import undefer

import app.db as db
from app.models.document import Document, ParseStatus
from app.schemas.record_explanations import SourceRef
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from tests.restore_helpers import restore_in_scope
from tests.test_documents import _auth, _ctx, _upload_bytes
from tests.test_record_explanation_sources import _load


def _pdf(pages, *, image=False):
    """Small real synthetic PDF; None is a page with no text layer."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    for text in pages:
        page_id = len(objects) + 1
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Resources << /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> /Contents {page_id + 1} 0 R >>".encode()
        )
        if image:
            objects[-1] = objects[-1].replace(
                b"/Resources <<",
                f"/Resources << /XObject << /Im1 {3 + 2 * len(pages)} 0 R >>".encode(),
            )
        stream = f"BT /F1 12 Tf 20 200 Td ({text}) Tj ET".encode() if text else b""
        if image:
            stream += b" q 80 0 0 80 20 60 cm /Im1 Do Q"
        objects.append(
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
        )
    objects[1] = (
        f"<< /Type /Pages /Count {len(pages)} /Kids [".encode()
        + b" ".join(f"{3 + 2 * i} 0 R".encode() for i in range(len(pages)))
        + b"] >>"
    )
    if image:
        objects.append(
            b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Length 3 >>\nstream\n\x00\x00\x00\nendstream"
        )
    data = b"%PDF-1.4\n"
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(data)
    data += f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode()
    data += b"".join(f"{off:010d} 00000 n \n".encode() for off in offsets[1:])
    return (
        data + f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    )


def test_digital_mixed_and_failed_pdf_coverage():
    from app.services.extract import extract_with_coverage

    text, coverage = extract_with_coverage(
        "application/pdf", "digital.pdf", _pdf(["Report first page", "Report second page"])
    )
    assert "Report second page" in text
    assert coverage["method"] == "pdf_text"
    assert (coverage["pages_total"], coverage["pages_read"], coverage["completeness"]) == (
        2,
        2,
        "complete",
    )
    _, mixed = extract_with_coverage(
        "application/pdf", "mixed.pdf", _pdf(["Report first page", None])
    )
    assert (mixed["pages_total"], mixed["pages_read"], mixed["completeness"]) == (2, 1, "unknown")
    text, failed = extract_with_coverage("application/pdf", "bad.pdf", b"broken")
    assert text == "" and failed["completeness"] == "unknown"
    assert failed["pages_total"] is None


def test_same_pdf_page_with_digital_header_and_raster_body_has_unknown_coverage():
    from app.services.extract import extract_with_coverage

    text, coverage = extract_with_coverage(
        "application/pdf", "mixed-page.pdf", _pdf(["Digital report header"], image=True)
    )
    assert "Digital report header" in text
    assert coverage["pages_total"] == coverage["pages_read"] == 1
    assert coverage["completeness"] == "unknown"


def test_scanned_pdf_cap_and_cropped_image_are_not_complete(monkeypatch):
    from app.services import extract

    raster = Mock(return_value=[object()] * 10)
    monkeypatch.setattr("pdf2image.convert_from_bytes", raster)
    monkeypatch.setattr(extract, "_ocr_one", lambda image: "Synthetic scanned page")
    text, coverage = extract.extract_with_coverage("application/pdf", "scan.pdf", _pdf([None] * 12))
    assert len(text.splitlines()) == 10
    assert coverage["method"] == "ocr"
    assert (coverage["pages_total"], coverage["pages_read"], coverage["completeness"]) == (
        12,
        10,
        "partial",
    )
    assert raster.call_args.kwargs["last_page"] == 10
    _, cropped = extract.extract_with_coverage("image/png", "cropped.png", b"crop")
    assert cropped["method"] == "ocr" and cropped["completeness"] == "unknown"
    assert cropped["pages_total"] is None


async def test_sandbox_optional_metadata_roundtrip_and_legacy():
    from app.services.parser_client import ParserClient
    from parser_runner.contract import (
        ExtractionCoverage,
        JobHeader,
        ParsedDocument,
        UploadPart,
        encode_result,
        frame,
        metadata,
    )
    from tests.parser_runner_helpers import ScriptedTransport

    coverage = ExtractionCoverage(
        method="ocr", pages_total=12, pages_read=10, completeness="partial"
    )
    for result, expected in (
        (b"".join(encode_result(ParsedDocument("Synthetic", coverage=coverage))), coverage),
        (
            frame(metadata({"type": "document", "text_bytes": 6, "pages": []}))
            + frame(b"Legacy")
            + frame(metadata({"type": "success"})),
            ExtractionCoverage(),
        ),
    ):
        client = ParserClient(
            "http://127.0.0.1",
            "t" * 32,
            transport=ScriptedTransport(result=result),
            allow_loopback=True,
        )
        async with client.reserve(JobHeader(family_id=UUID(int=1))) as reservation:
            parsed = await reservation.execute((UploadPart(b"x", "text/plain", "source.txt"),))
        assert parsed.coverage == expected


def test_clean_extractor_imports_no_secrets():
    import subprocess
    import sys

    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from app.services.extract import extract_with_coverage; extract_with_coverage('text/plain','x.txt',b'x'); assert not any(k.startswith(('app.config','app.db','app.models','app.security')) for k in sys.modules)",
        ],
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


async def _document(
    client, ctx, text="Heading\n\n| Test | Value |\n| --- | --- |\n| Synthetic | 7 |", coverage=None
):
    response = await _upload_bytes(client, *ctx, "report.txt", b"Original raw file", "text/plain")
    assert response.status_code == 201, response.text
    ident = UUID(response.json()[0]["id"])
    async with db.SessionLocal() as session:
        doc = await session.get(Document, ident)
        async with open_family_cipher(
            session, UUID(ctx[1]), Principal.worker("test"), reason="synthetic document evidence"
        ) as cipher:
            doc.text_ciphertext = (
                cipher.encrypt_str(text, context=doc.aad_context("text_ciphertext"))
                if text
                else None
            )
            doc.extraction_metadata_ciphertext = None
            if coverage is not None:
                doc.extraction_metadata_ciphertext = cipher.encrypt_str(
                    json.dumps(coverage), context=doc.aad_context("extraction_metadata_ciphertext")
                )
        doc.parse_status = ParseStatus.parsed if text else ParseStatus.failed
        await session.commit()
    return ident


async def test_stored_passages_legacy_revision_and_no_ocr(client, monkeypatch):
    ctx = await _ctx(client, "document@example.com")
    ident = await _document(client, ctx)
    monkeypatch.setattr(
        "app.services.documents.parse_document_isolated",
        AsyncMock(side_effect=AssertionError("No synchronous OCR")),
    )
    snapshot = await _load(client, ctx, "document", ident)
    assert snapshot.coverage.completeness == "unknown"
    assert snapshot.coverage.scope == "extracted_text"
    assert "".join(b.text for b in snapshot.blocks) == snapshot.canonical["text"]
    assert "Heading\n\n| Test |" in snapshot.blocks[0].text
    assert snapshot.revision == (await _load(client, ctx, "document", ident)).revision
    async with db.SessionLocal() as session:
        doc = await session.get(Document, ident)
        async with open_family_cipher(
            session, UUID(ctx[1]), Principal.worker("test"), reason="synthetic coverage update"
        ) as cipher:
            doc.extraction_metadata_ciphertext = cipher.encrypt_str(
                json.dumps({"method": "text", "completeness": "complete"}),
                context=doc.aad_context("extraction_metadata_ciphertext"),
            )
        await session.commit()
    changed = await _load(client, ctx, "document", ident)
    assert changed.revision != snapshot.revision
    assert changed.coverage.completeness == "complete"
    assert [b.id for b in changed.blocks] == [b.id for b in snapshot.blocks]
    empty = await _document(client, ctx, text="")
    from app.services.record_explanations.sources import ExplanationUnavailable

    with pytest.raises(ExplanationUnavailable, match="no_readable_text"):
        await _load(client, ctx, "document", empty)


async def test_document_budget_and_adapter_completeness(client):
    from app.schemas.record_explanations import SourceKind
    from app.services.record_explanations.sources import (
        LOADERS,
        ExplanationUnavailable,
        prepare_evidence,
    )

    assert set(LOADERS) == {kind.value for kind in SourceKind}
    ctx = await _ctx(client, "budget@example.com")
    text = "Table heading\n| literal | columns |\n" * 900
    ident = await _document(client, ctx, text=text)
    snapshot = await _load(client, ctx, "document", ident)
    assert "".join(b.text for b in snapshot.blocks) == text
    with pytest.raises(ExplanationUnavailable, match="selection_required"):
        prepare_evidence([snapshot], None)
    original = snapshot.model_dump()
    assert prepare_evidence([snapshot], [snapshot.blocks[0].id]) == [snapshot.blocks[0]]
    assert snapshot.model_dump() == original


@pytest.mark.parametrize("denial", ["private", "family", "member", "nonmember", "flag"])
async def test_document_authorization_precedes_decryption(client, monkeypatch, denial):
    from app.models.feature_flag import FeatureFlag
    from app.services.record_explanations.sources import ExplanationUnavailable, load_source

    ctx = await _ctx(client, "auth-document@example.com")
    ident = await _document(client, ctx)
    other = await _ctx(client, "other-document@example.com")
    if denial in ("private", "flag"):
        async with db.SessionLocal() as session:
            if denial == "private":
                (await session.get(Document, ident)).exclude_from_processing = True
            else:
                session.add(FeatureFlag(key="documents", default_enabled=False))
            await session.commit()
    token = other[0] if denial == "nonmember" else ctx[0]
    user = (await client.get("/me", headers=_auth(token))).json()["id"]
    boundary = Mock(side_effect=AssertionError("must not decrypt"))
    monkeypatch.setattr(
        "app.services.record_explanations.document_source.open_family_cipher", boundary
    )
    async with db.SessionLocal() as session:
        with pytest.raises(ExplanationUnavailable):
            await load_source(
                session,
                UUID(other[1] if denial == "family" else ctx[1]),
                SourceRef(kind="document", id=ident),
                Principal.user(user),
                user_id=UUID(user),
                expected_member_id=uuid4() if denial == "member" else None,
            )
    boundary.assert_not_called()


@pytest.mark.parametrize("vision", [True, False])
async def test_parse_persists_actual_replacement_coverage_and_storage_cap(
    client, monkeypatch, vision
):
    from app.services import documents
    from app.services.sandbox import ExtractionCoverage, ParsedDocument

    ctx = await _ctx(client, "parse-coverage@example.com")
    ident = await _document(client, ctx)
    coverage = ExtractionCoverage(
        method="ocr", pages_total=12, pages_read=10, completeness="partial"
    )
    monkeypatch.setattr(
        documents,
        "parse_document_isolated",
        AsyncMock(return_value=ParsedDocument("OCR preserved", (b"png",) * 8, coverage)),
    )
    # Exercise the existing storage cap with admitted physical lines.
    vision_text = ("v" * 9999 + "\n") * 20 + "v"
    monkeypatch.setattr(
        documents, "vision_read", AsyncMock(return_value=vision_text if vision else "")
    )
    from app.services import extract_llm

    monkeypatch.setattr(extract_llm, "llm_second_read_enabled", lambda: False)
    async with db.SessionLocal() as session:
        assert (
            await documents.parse_document(session, ident, Principal.worker("test"))
            == ParseStatus.parsed
        )
        await session.commit()
        doc = await session.scalar(
            select(Document)
            .where(Document.id == ident)
            .options(
                undefer(Document.text_ciphertext), undefer(Document.extraction_metadata_ciphertext)
            )
        )
        async with open_family_cipher(
            session, UUID(ctx[1]), Principal.worker("test"), reason="verify metadata"
        ) as cipher:
            stored = json.loads(
                cipher.decrypt_str(
                    doc.extraction_metadata_ciphertext,
                    context=doc.aad_context("extraction_metadata_ciphertext"),
                )
            )
            text = cipher.decrypt_str(
                doc.text_ciphertext, context=doc.aad_context("text_ciphertext")
            )
    assert stored["method"] == ("vision_ocr" if vision else "ocr")
    assert stored["pages_read"] == (8 if vision else 10)
    assert stored["pages_total"] == 12 and stored["completeness"] == "partial"
    assert stored["text_truncated"] is vision
    assert text == (vision_text[:200_000] if vision else "OCR preserved")


@pytest.mark.parametrize("enabled", [False, True])
async def test_document_coverage_fails_closed_without_runner(
    monkeypatch, refusing_parser_client, enabled
):
    from app.config import get_settings
    from app.services.documents import parse_document_isolated
    from parser_runner.contract import ParserFailure

    local = Mock(side_effect=AssertionError("local extraction forbidden"))
    monkeypatch.setattr(get_settings(), "parser_sandbox", enabled)
    monkeypatch.setattr("app.services.extract.extract_with_coverage", local)
    with pytest.raises(ParserFailure, match="parser_unavailable"):
        await parse_document_isolated("text/plain", "report.txt", b"Report", family_id=UUID(int=1))
    local.assert_not_called()


async def test_metadata_survives_rotation_and_backup_restore(client, db_session):
    import base64
    import zipfile

    from app.backup.archive import create_backup_archive, restore_backup_archive
    from tests.key_change_helpers import change_family_keys
    from tests.test_scaling_backup import _ctx as recovery_ctx

    token, family, member, _ = await recovery_ctx(client, "roundtrip-document@example.com")
    coverage = {"method": "ocr", "pages_total": 12, "pages_read": 10, "completeness": "partial"}
    ident = await _document(client, (token, family, member), coverage=coverage)
    async with db.SessionLocal() as session:
        before = await session.scalar(
            select(Document.extraction_metadata_ciphertext).where(Document.id == ident)
        )
        recovery = await change_family_keys(session, UUID(family), Principal.worker("test"))
        await session.commit()
        after = await session.scalar(
            select(Document.extraction_metadata_ciphertext).where(Document.id == ident)
        )
        assert after != before
        archive, _ = await create_backup_archive(session, UUID(family), Principal.worker("test"))
        blob = archive.read()
        archive.close()
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        manifest = json.loads(z.read("manifest.json"))
    saved = next(row for row in manifest["tables"]["documents"] if row["id"] == str(ident))
    assert base64.b64decode(saved["extraction_metadata_ciphertext"]) == after
    await restore_in_scope(
        restore_backup_archive, db_session, blob, recovery, Principal.worker("restore")
    )
    await db_session.commit()
    doc = await db_session.scalar(
        select(Document)
        .where(Document.id == ident)
        .options(undefer(Document.extraction_metadata_ciphertext))
    )
    async with open_family_cipher(
        db_session, UUID(family), Principal.worker("test"), reason="verify restored provenance"
    ) as cipher:
        assert (
            json.loads(
                cipher.decrypt_str(
                    doc.extraction_metadata_ciphertext,
                    context=doc.aad_context("extraction_metadata_ciphertext"),
                )
            )
            == coverage
        )


pytestmark = pytest.mark.usefixtures("host_restore_runner")
