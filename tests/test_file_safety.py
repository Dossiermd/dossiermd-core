"""Byte identification is conservative and independent of scan approval."""

import io
import zipfile
from dataclasses import FrozenInstanceError

import pytest

from app.services.file_safety import classify_file, file_response_headers, safe_file_name
from tests.file_safety_helpers import (
    CORPUS,
    FILE_ID,
    ZIP_FIXTURE_TIMESTAMP,
    fixture_pdf,
    fixture_zip,
    load_goldens,
)

pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize("case", load_goldens(), ids=lambda c: c["id"])
def test_file_safety_golden(case):
    result = classify_file(case["filename"], case["declared_type"], bytes.fromhex(case["head_hex"]))
    assert (result.content_type, result.suffix, result.preview_kind) == (
        case["expected_type"],
        case["expected_suffix"],
        case["expected_kind"],
    )
    assert result.scan_eligible
    assert safe_file_name(FILE_ID, result) == f"{FILE_ID}.{case['expected_suffix']}"
    assert result.disposition == (
        "inline" if result.preview_kind in {"image", "pdf", "text"} else "attachment"
    )


def test_conflicting_active_suffix_cannot_be_forced_inline():
    safety = classify_file("scan.HTML. ", "application/pdf", b"%PDF-1.7\n")
    headers = file_response_headers(FILE_ID, safety, download=False)
    assert safety.preview_kind == "unsupported"
    assert headers["content-disposition"] == (
        f"attachment; filename=\"{FILE_ID}.bin\"; filename*=UTF-8''{FILE_ID}.bin"
    )
    assert headers["cache-control"] == "no-store"
    assert headers["x-content-type-options"] == "nosniff"
    assert (
        headers["content-security-policy"] == "default-src 'none'; sandbox; frame-ancestors 'none'"
    )


def test_safe_inline_can_be_forced_to_download_and_decision_is_immutable():
    safety = classify_file("scan.pdf", None, b"%PDF-1.7\n")
    assert file_response_headers(FILE_ID, safety, download=False)["content-disposition"].startswith(
        "inline;"
    )
    assert file_response_headers(FILE_ID, safety, download=True)["content-disposition"].startswith(
        "attachment;"
    )
    with pytest.raises(FrozenInstanceError):
        safety.suffix = "html"


def test_prefix_budget_precedes_work():
    with pytest.raises(ValueError, match="file_signature_limit"):
        classify_file("x.pdf", "application/pdf", b"x" * 65_537)
    assert classify_file("x.txt", None, b"x" * 65_536).preview_kind == "text"
    assert classify_file("x.txt", None, b"").preview_kind == "unsupported"


@pytest.mark.parametrize("suffix", ["html", "htm", "svg", "svgz", "js", "mjs", "xhtml", "xml"])
@pytest.mark.parametrize("tail", ["", ". ", "\t. "])
def test_active_suffix_wins(suffix, tail):
    assert (
        classify_file(f"scan.pdf.{suffix.upper()}{tail}", "application/pdf", b"%PDF-1.7").suffix
        == "bin"
    )


@pytest.mark.parametrize(
    "name", [None, "scan", "a/b.pdf", "a\\b.pdf", "scan\x00.pdf", "scan\n.pdf", "scan\x7f.pdf"]
)
def test_ambiguous_names_are_binary(name):
    assert classify_file(name, "application/pdf", b"%PDF-1.7").suffix == "bin"


@pytest.mark.parametrize(
    "mime",
    [
        "application/ＰＤＦ",
        "application/pdf\x00",
        "image/*",
        "text/*",
        "application/vendor+xml",
        "image/png",
    ],
)
def test_non_ascii_wildcard_and_conflicting_mime_are_binary(mime):
    assert classify_file("scan.pdf", mime, b"%PDF-1.7").suffix == "bin"


@pytest.mark.parametrize("head", [b"\xff", b"text\x00data", b"\xc3invalid", b"bad\xe2"])
def test_invalid_utf8_is_not_text(head):
    assert classify_file("text.txt", None, head).suffix == "bin"


def test_utf8_prefix_cut_at_budget_is_allowed_but_invalid_internal_bytes_are_not():
    assert classify_file("text.txt", None, b"a" * 65_535 + b"\xe2").preview_kind == "text"
    assert classify_file("text.txt", None, b"\xff" + b"a" * 65_534 + b"\xe2").suffix == "bin"


@pytest.mark.parametrize("order", ["little", "big"])
def test_preambleless_dicom_tag_bounds(order):
    prefix = (8).to_bytes(2, order) + (0x16).to_bytes(2, order)
    explicit = prefix + b"UI" + (4).to_bytes(2, order) + b"1.2\0"
    implicit = prefix + (4).to_bytes(4, order) + b"1.2\0"
    assert classify_file("x.dcm", None, explicit).preview_kind == "dicom"
    assert classify_file("x.dcm", None, implicit).preview_kind == "dicom"
    assert classify_file("x.dcm", None, explicit[:8]).suffix == "bin"
    assert classify_file("x.dcm", None, prefix + b"ZZ\x04\x00xxxx").suffix == "bin"
    assert classify_file("x.dcm", None, prefix + b"\xff" * 4).suffix == "bin"


@pytest.mark.parametrize(
    "head", [b"<notClinicalDocument/>", b"<!DOCTYPE x><ClinicalDocument/>", b"<ClinicalDocuments/>"]
)
def test_arbitrary_xml_is_not_cda(head):
    assert classify_file("report.cda", "application/x-cdax", head).suffix == "bin"


@pytest.mark.parametrize(
    "head",
    [b"not headers\n\nbody", b"From: x\nBad header\n\nbody", b"From: x\n", b"From: x\x00\n\nbody"],
)
def test_email_requires_legal_complete_headers(head):
    assert classify_file("mail.eml", "message/rfc822", head).suffix == "bin"


def test_corpus_is_reproducible_and_zip_timestamps_are_fixed():
    assert fixture_pdf() == (CORPUS / "control.pdf").read_bytes()
    assert fixture_pdf(actions=True) == (CORPUS / "actions.pdf").read_bytes()
    with zipfile.ZipFile(CORPUS / "control.docx") as archive:
        files = {info.filename: archive.read(info) for info in archive.infolist()}
        assert all(info.date_time == ZIP_FIXTURE_TIMESTAMP for info in archive.infolist())
    assert fixture_zip(files) == (CORPUS / "control.docx").read_bytes()
    with zipfile.ZipFile(io.BytesIO(fixture_zip({"x": b"y"}))) as archive:
        assert archive.infolist()[0].date_time == ZIP_FIXTURE_TIMESTAMP
