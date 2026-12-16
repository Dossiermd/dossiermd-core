# tests/test_inbound_mime_split.py
"""Email in: splitting a forwarded email into body + real attachments (pure, no sandbox)."""

from __future__ import annotations

import base64
import datetime
import io
import json
import pathlib
import random
import subprocess
import sys
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from html.parser import HTMLParser

import pytest
from PIL import Image

from app.services.inbound_mail import mime_split
from app.services.inbound_mail.constants import (
    BODY_TEXT_MAX,
    INLINE_LOGO_MAX_BYTES,
    MAX_ATTACHMENTS,
    MAX_NESTING,
    PIXEL_MAX_BYTES,
)
from app.services.inbound_mail.mime_split import (
    html_to_text,
    minimal_email,
    parse_forward_block,
    result_from_json,
    result_to_json,
    safe_filename,
    split_message,
)
from app.services.inbound_mail.types import SplitResult
from tests import inbound_mail_fixtures as fx

UTC = datetime.UTC


@pytest.mark.parametrize(
    "unfinished",
    [
        '<style>Report </style note="',
        '<script>Report </script note="',
        "<!-- unfinished ",
        '<!DOCTYPE unfinished "',
        '<div note="',
    ],
)
def test_structural_eof_fallback_preserves_markers_after_incomplete_markup(unfinished):
    source = "<p>Please file.</p>" + unfinished + "<p>Haemoglobin 135 g/L</p>"
    raw = b"Content-Type: text/html; charset=utf-8\r\n\r\n" + source.encode()
    result = result_from_json(result_to_json(split_message(raw)))
    emitted = BytesParser(policy=policy.default).parsebytes(minimal_email(result, []))
    assert "Haemoglobin 135 g/L" in emitted.get_content()


def test_html_parser_eof_detection_internals_are_stable():
    parser = HTMLParser(convert_charrefs=True)
    assert parser.rawdata == "" and parser.cdata_elem is None, "HTMLParser internals changed"
    parser.feed('<style>pending </style note="')
    assert parser.rawdata and parser.cdata_elem == "style", "HTMLParser EOF internals changed"
    parser.close()
    assert parser.cdata_elem == "style", "HTMLParser CDATA EOF internals changed"
    parser = HTMLParser(convert_charrefs=True)
    parser.feed("prefix <!-- pending")
    assert parser.rawdata == "<!-- pending", "HTMLParser comment buffering changed"


def test_split_preserves_complete_subject_for_privacy_decision():
    subject = "x " * 600 + "#PRIVATE"
    raw = fx.plain_trusted_forward(subject=subject)
    for include_data in (True, False):
        result = result_from_json(result_to_json(split_message(raw, include_data=include_data)))
        assert "#private" in result.subject.lower()


def test_structural_split_never_decodes_or_inspects_body(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("structural split inspected body content")

    monkeypatch.setattr(mime_split, "_text_of", forbidden)
    monkeypatch.setattr(mime_split, "html_to_text", forbidden)
    monkeypatch.setattr(mime_split, "parse_forward_block", forbidden)
    raw = fx.gmail_inline_forward()
    result = split_message(raw, include_data=False)
    assert result.body_text == ""
    assert result.original_from is None
    assert [p.kind for p in result.parts] == ["attachment"]


def _part(result: SplitResult, filename: str):
    return next(p for p in result.parts if p.filename == filename)


def test_plain_forward_has_body_and_no_parts() -> None:
    r = split_message(fx.plain_trusted_forward(body="Please file this."))
    assert r.body_text == "Please file this."
    assert r.parts == []
    assert (r.from_address, r.subject) == ("maya@example.com", "Fwd: hello")
    assert r.message_id and "@example.com" in r.message_id
    assert r.sent_at == datetime.datetime(2026, 9, 29, 10, 0, tzinfo=UTC)


def test_gmail_inline_forward_reads_the_original_sender_and_date() -> None:
    r = split_message(fx.gmail_inline_forward())
    assert r.original_from == "results@quest.example"
    assert r.original_sent_at == datetime.datetime(2026, 9, 28, 9, 12, tzinfo=UTC)
    pdf = _part(r, "results.pdf")
    assert (pdf.part_id, pdf.kind, pdf.content_type) == ("2", "attachment", "application/pdf")
    assert pdf.data == fx.PDF_BYTES and pdf.size == len(fx.PDF_BYTES)
    assert "Dear Maya Smith" in r.body_text


def test_outlook_inline_forward() -> None:
    r = split_message(fx.outlook_inline_forward())
    assert r.original_from == "patel@clinic.example"
    assert r.original_sent_at == datetime.datetime(2026, 9, 28, 9, 12, tzinfo=UTC)
    assert _part(r, "letter.pdf").kind == "attachment"


def test_apple_mail_forward() -> None:
    r = split_message(fx.apple_mail_forward())
    assert r.original_from == "desk@clinic.example"
    assert r.original_sent_at == datetime.datetime(
        2026, 9, 28, 9, 12, tzinfo=datetime.timezone(datetime.timedelta(hours=1))
    )
    assert "14 October at 10:40" in r.body_text


def test_forward_as_attachment_unwraps_the_inner_email() -> None:
    r = split_message(fx.forward_as_attachment())
    assert r.original_from == "results@quest.example"
    assert r.original_sent_at == datetime.datetime(2026, 9, 28, 9, 12, tzinfo=UTC)
    assert _part(r, "results.pdf").part_id == "2.2"
    assert "---------- Forwarded message ----------" in r.body_text
    assert "Dear Maya Smith" in r.body_text
    assert not any(p.content_type == "message/rfc822" for p in r.parts)


def test_nested_forward_as_attachment_keeps_inner_pdf() -> None:
    """The real PDF sits two message/rfc822 levels down."""
    r = split_message(fx.forward_as_attachment_nested())
    pdf = _part(r, "inner-results.pdf")
    assert (pdf.part_id, pdf.kind) == ("2.2.2", "attachment")
    assert pdf.data == fx.PDF_BYTES


def test_part_ids_are_stable_across_splits() -> None:
    raw = fx.forward_as_attachment_nested()
    with_data = split_message(raw, include_data=True)
    without = split_message(raw, include_data=False)
    assert [(p.part_id, p.filename, p.kind) for p in with_data.parts] == [
        (p.part_id, p.filename, p.kind) for p in without.parts
    ]
    assert all(p.data is None for p in without.parts)
    assert without.body_text == ""
    assert with_data.body_text


def test_ics_part_is_kind_ics() -> None:
    ics = _part(split_message(fx.ics_request(uid="u-1")), "invite.ics")
    assert ics.kind == "ics" and ics.content_type == "text/calendar"
    assert ics.data is not None and ics.data.startswith(b"BEGIN:VCALENDAR")


def test_tracking_pixel_and_logo_are_dropped_but_a_real_inline_image_is_kept() -> None:
    [pixel] = [p for p in split_message(fx.with_tracking_pixel()).parts]
    assert (pixel.kind, pixel.drop_reason, pixel.data) == ("dropped", "tracking_pixel", None)
    logo_mail = split_message(fx.with_cid_logo())
    assert _part(logo_mail, "logo.png").drop_reason == "logo"
    assert _part(logo_mail, "results.pdf").kind == "attachment"
    assert _part(split_message(fx.with_large_inline_image()), "scan.png").kind == "attachment"


def test_smime_signature_and_vcard_are_dropped() -> None:
    signed = split_message(fx.smime_signed())
    assert _part(signed, "smime.p7s").drop_reason == "signature"
    assert _part(signed, "results.pdf").kind == "attachment"
    assert _part(split_message(fx.with_vcard()), "contact.vcf").drop_reason == "vcard"


def test_password_pdf_and_zip_are_kept_as_attachments() -> None:
    assert _part(split_message(fx.password_pdf_forward()), "locked.pdf").kind == "attachment"
    assert _part(split_message(fx.with_zip()), "results.zip").kind == "attachment"


def test_rfc2231_and_encoded_word_filenames_decode() -> None:
    """A nested part keeps its own part id."""
    r = split_message(fx.encoded_filenames())
    names = {p.filename for p in r.parts}
    assert {"Befund_Übersicht.pdf", "Blutbild_März.pdf"} <= names
    assert r.subject == "Befund für Maya"


def test_filename_path_traversal_is_neutralised() -> None:
    """A nested part keeps its own part id."""
    r = split_message(fx.path_traversal_filename())
    names = [p.filename for p in r.parts]
    assert names == ["passwd", "evil.pdf", "attachment-4.pdf"]
    assert all("/" not in n and "\\" not in n and not n.startswith(".") for n in names)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("report.pdf", "report.pdf"),
        ("  spaced   out .pdf ", "spaced out .pdf"),
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\x\\scan.jpg", "scan.jpg"),
        ("...hidden", "hidden"),
        ("bad\x00name\x1f.pdf", "badname.pdf"),
        ("=?UTF-8?B?QmVmdW5kLnBkZg==?=", "Befund.pdf"),
        ("", "attachment-3.pdf"),
        (None, "attachment-3.pdf"),
        ("a" * 300 + ".pdf", "a" * 196 + ".pdf"),
    ],
)
def test_safe_filename(name, expected) -> None:
    assert safe_filename(name, "3", "application/pdf") == expected


def test_forward_deeper_than_the_limit_is_kept_as_an_eml() -> None:
    r = split_message(fx.deeply_nested(depth=5))
    assert not any(p.filename == "deep.pdf" for p in r.parts)
    [eml] = [p for p in r.parts if p.content_type == "message/rfc822"]
    assert (eml.part_id, eml.kind) == ("2.2.2.2", "attachment")
    assert eml.filename.endswith(".eml")
    assert eml.data is not None and b"deep.pdf" in eml.data


def test_too_many_attachments_are_dropped() -> None:
    r = split_message(fx.many_attachments(n=MAX_ATTACHMENTS + 5))
    kept = [p for p in r.parts if p.kind == "attachment"]
    dropped = [p for p in r.parts if p.kind == "dropped"]
    assert len(kept) == MAX_ATTACHMENTS
    assert len(dropped) == 5
    assert all(p.drop_reason == "too_many_parts" and p.data is None for p in dropped)


def test_malformed_message_does_not_raise() -> None:
    r = split_message(fx.malformed())
    assert isinstance(r, SplitResult)
    assert r.from_address is None


def test_html_only_body_is_converted_without_script_or_style() -> None:
    r = split_message(fx.html_only())
    assert "Your appointment is on 14 October." in r.body_text
    assert "alert" not in r.body_text and "color:red" not in r.body_text
    assert "<" not in r.body_text


def test_body_text_is_capped() -> None:
    r = split_message(fx.plain_trusted_forward(body="x" * (BODY_TEXT_MAX + 5000)))
    assert len(r.body_text) == BODY_TEXT_MAX


def test_json_round_trip() -> None:
    r = split_message(fx.forward_as_attachment_nested())
    assert result_from_json(result_to_json(r)) == r


def test_minimal_email_is_single_part_utf8_and_lists_saved_files() -> None:
    r = split_message(fx.gmail_inline_forward())
    msg = BytesParser(policy=policy.default).parsebytes(minimal_email(r, ["results.pdf"]))
    assert not msg.is_multipart()
    assert msg.get_content_type() == "text/plain"
    assert msg.get_content_charset() == "utf-8"
    assert msg["Content-Transfer-Encoding"] == "8bit"
    text = msg.get_content()
    assert "Dear Maya Smith" in text
    assert "Attachments saved separately: results.pdf" in text
    assert msg["Subject"] == "Fwd: Your lab results"
    assert msg["From"] == "maya@example.com"
    assert msg["To"] is None


def test_minimal_email_neutralises_header_injection() -> None:
    r = SplitResult(
        from_address="a@example.com",
        subject="Hi\r\nBcc: evil@example.com",
        sent_at=None,
        message_id="x@y",
        original_from=None,
        original_sent_at=None,
        body_text="body",
        parts=[],
    )
    msg = BytesParser(policy=policy.default).parsebytes(minimal_email(r, []))
    assert msg["Bcc"] is None
    assert msg["Subject"] == "Hi Bcc: evil@example.com"


@pytest.mark.parametrize(
    ("text", "sender", "when"),
    [
        (
            fx.GMAIL_FORWARD_BODY,
            "results@quest.example",
            datetime.datetime(2026, 9, 28, 9, 12, tzinfo=UTC),
        ),
        (
            fx.OUTLOOK_FORWARD_BODY,
            "patel@clinic.example",
            datetime.datetime(2026, 9, 28, 9, 12, tzinfo=UTC),
        ),
        (
            fx.APPLE_FORWARD_BODY,
            "desk@clinic.example",
            datetime.datetime(
                2026, 9, 28, 9, 12, tzinfo=datetime.timezone(datetime.timedelta(hours=1))
            ),
        ),
        (
            "-----Original Message-----\nFrom: Lab <lab@example.org>\nSent: Mon, 28 Sep 2026 09:12:00 +0100\n",
            "lab@example.org",
            datetime.datetime(
                2026, 9, 28, 9, 12, tzinfo=datetime.timezone(datetime.timedelta(hours=1))
            ),
        ),
        (
            "---------- Forwarded message ---------\nFrom: Mon, Sep 28, 2026 at 9:12 PM\n",
            None,
            None,
        ),
        ("No forward here.\nFrom: someone@example.org\n", None, None),
    ],
)
def test_parse_forward_block(text, sender, when) -> None:
    assert parse_forward_block(text) == (sender, when)


def test_html_to_text() -> None:
    html = "<p>Line one<br>Line&nbsp;two</p><div>Three</div><script>x()</script>"
    assert html_to_text(html) == "Line one\nLine two\nThree"


@pytest.mark.parametrize("tag", ["script", "style", "head", "title"])
def test_html_to_text_keeps_unclosed_element_text(tag) -> None:
    assert "hidden-content" in html_to_text(f"<p>Visible</p><{tag}>hidden-content")


# Regression cases found while checking hostile inputs and the Contract's hard limits.


def test_excessive_parser_nesting_does_not_crash_or_lose_outer_headers() -> None:
    raw = b"Content-Type: text/plain\r\n\r\nbody"
    for index in range(sys.getrecursionlimit() + 100):
        boundary = f"b{index}".encode()
        raw = (
            b"Content-Type: multipart/mixed; boundary="
            + boundary
            + b"\r\n\r\n--"
            + boundary
            + b"\r\n"
            + raw
            + b"\r\n--"
            + boundary
            + b"--\r\n"
        )
    raw = b"From: test@fake.test\r\nSubject: nested\r\n" + raw
    result = split_message(raw)
    assert result.from_address == "test@fake.test"
    assert result.subject == "nested"
    assert len(result.body_text) <= BODY_TEXT_MAX
    [opaque] = result.parts
    assert (opaque.part_id, opaque.content_type, opaque.kind) == (
        "1",
        "message/rfc822",
        "dropped",
    )
    assert opaque.drop_reason == "blocked_container"
    assert opaque.filename.endswith(".eml")
    assert opaque.data is None and opaque.size == len(raw)
    [metadata] = split_message(raw, include_data=False).parts
    assert metadata.data is None
    assert (metadata.kind, metadata.drop_reason) == ("dropped", "blocked_container")
    assert (metadata.part_id, metadata.size) == (opaque.part_id, len(raw))


def test_a_tiny_jpeg_above_the_byte_threshold_is_still_a_tracking_pixel() -> None:
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, format="JPEG")
    # JPEG permits data after EOI: dimensions, rather than file size, identify this pixel.
    data = buffer.getvalue() + b"x" * PIXEL_MAX_BYTES
    message = EmailMessage()
    message.set_content("body")
    message.add_attachment(data, maintype="image", subtype="jpeg", filename="pixel.jpg")
    [part] = split_message(message.as_bytes()).parts
    assert (part.kind, part.drop_reason, part.data) == ("dropped", "tracking_pixel", None)


def test_malformed_builder_also_stamps_a_fresh_message_id() -> None:
    first = BytesParser(policy=policy.default).parsebytes(fx.malformed())
    second = BytesParser(policy=policy.default).parsebytes(fx.malformed())
    assert first["Message-ID"] and second["Message-ID"]
    assert first["Message-ID"] != second["Message-ID"]


@pytest.mark.parametrize("depth", [0, 1, MAX_NESTING, MAX_NESTING + 1])
def test_forward_nesting_limit_keeps_every_file_or_an_opaque_email(depth) -> None:
    result = split_message(fx.deeply_nested(depth=depth))
    [part] = [part for part in result.parts if part.kind == "attachment"]
    assert part.data
    if depth <= MAX_NESTING:
        assert part.content_type == "application/pdf"
        assert part.data == fx.PDF_BYTES
    else:
        assert part.content_type == "message/rfc822"
        assert part.data and b"deep.pdf" in part.data


@pytest.mark.parametrize(
    ("size", "inline", "reason"),
    [
        (PIXEL_MAX_BYTES - 1, False, "tracking_pixel"),
        (PIXEL_MAX_BYTES, False, None),
        (INLINE_LOGO_MAX_BYTES - 1, True, "logo"),
        (INLINE_LOGO_MAX_BYTES, True, None),
    ],
)
def test_image_byte_thresholds_are_strict_and_dropped_bytes_are_absent(
    size, inline, reason
) -> None:
    data = fx.png_bytes(5, 5)
    data += b"x" * (size - len(data))
    message = EmailMessage()
    message.set_content("body")
    message.add_attachment(
        data,
        maintype="image",
        subtype="png",
        filename="image.png",
        disposition="inline" if inline else "attachment",
    )
    raw = message.as_bytes()
    [part] = split_message(raw).parts
    assert part.size == size
    assert part.drop_reason == reason
    assert part.kind == ("dropped" if reason else "attachment")
    assert part.data == (None if reason else data)
    [metadata] = split_message(raw, include_data=False).parts
    assert metadata.data is None
    assert (metadata.size, metadata.kind, metadata.drop_reason) == (size, part.kind, reason)


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"\x00\xffgarbage",
        b"From: <<<\r\nDate: nonsense\r\n\r\nbody",
        b"Content-Type: text/plain; charset=unknown-charset\r\n\r\n\xff",
        b"Content-Type: application/pdf\r\nContent-Transfer-Encoding: base64\r\n\r\na===!",
        b"Content-Type: application/pdf\r\nContent-Disposition: attachment; filename*=X''broken\r\n\r\ndata",
        b'Content-Type: multipart/mixed; boundary="\xff"\r\n\r\n--\xff\r\nContent-Type: application/pdf\r\n\r\ndata\r\n--\xff--',
        b'Content-Type: application/pdf\r\nContent-Disposition: attachment; filename="=?utf-16?b?AA==?="\r\n\r\ndata',
    ],
    ids=[
        "empty",
        "binary",
        "bad-headers",
        "unknown-charset",
        "bad-base64",
        "bad-rfc2231",
        "bad-boundary",
        "bad-encoded-word",
    ],
)
def test_hostile_mime_corpus_is_total_and_stable(raw) -> None:
    full = split_message(raw)
    metadata = split_message(raw, include_data=False)
    assert isinstance(full, SplitResult)
    assert len(full.body_text) <= BODY_TEXT_MAX
    assert metadata.body_text == ""
    assert [(p.part_id, p.filename, p.size, p.kind) for p in full.parts] == [
        (p.part_id, p.filename, p.size, p.kind) for p in metadata.parts
    ]
    assert all(p.data is None for p in metadata.parts)
    assert result_from_json(json.loads(json.dumps(result_to_json(full)))) == full


@pytest.mark.parametrize(
    "builder",
    [
        fx.plain_trusted_forward,
        fx.forward_with_text_attachment,
        fx.gmail_inline_forward,
        fx.outlook_inline_forward,
        fx.apple_mail_forward,
        fx.forward_as_attachment,
        fx.forward_as_attachment_nested,
        fx.ics_request,
        fx.ics_cancel,
        fx.password_pdf_forward,
        fx.with_tracking_pixel,
        fx.with_cid_logo,
        fx.with_large_inline_image,
        fx.smime_signed,
        fx.with_vcard,
        fx.with_zip,
        fx.encoded_filenames,
        fx.path_traversal_filename,
        fx.deeply_nested,
        fx.many_attachments,
        fx.html_only,
    ],
)
def test_shared_email_builders_are_fresh_and_unsigned(builder) -> None:
    first = BytesParser(policy=policy.default).parsebytes(builder())
    second = BytesParser(policy=policy.default).parsebytes(builder())
    assert first["Message-ID"] and second["Message-ID"]
    assert first["Message-ID"] != second["Message-ID"]
    assert first["DKIM-Signature"] is None


def test_splitter_imports_only_stdlib_and_the_two_pure_shared_modules() -> None:
    code = (
        "import json, sys\n"
        "import app.services.inbound_mail.mime_split\n"
        "bad = sorted(m for m in sys.modules if m.startswith("
        "('app.config', 'app.db', 'app.security', 'app.models')))\n"
        "print(json.dumps(bad))\n"
    )
    completed = subprocess.run(  # noqa: S603 - fixed interpreter and code, no shell
        [sys.executable, "-c", code],
        cwd=pathlib.Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(completed.stdout) == []


# Reproductions of review findings.


def _pdf_mime(*, disposition: bytes = b'attachment; filename="report.pdf"') -> bytes:
    return (
        b"Content-Type: application/pdf\r\nContent-Disposition: "
        + disposition
        + b"\r\nContent-Transfer-Encoding: base64\r\n\r\n"
        + base64.b64encode(fx.PDF_BYTES)
        + b"\r\n"
    )


@pytest.mark.parametrize("include_data", [True, False])
@pytest.mark.parametrize("hostile", ["utf7-filename", "nested-comments"])
def test_hostile_deferred_headers_quarantine_the_whole_raw_email(include_data, hostile) -> None:
    raw = _pdf_mime(disposition=b"attachment; filename*=utf-7''%2B2AA-.pdf")
    if hostile == "nested-comments":
        raw = (
            b"Content-Type: application/pdf "
            + b"(" * 1200
            + b"comment"
            + b")" * 1200
            + b"\r\n\r\n"
            + fx.PDF_BYTES
        )
    result = split_message(raw, include_data=include_data)
    [part] = result.parts
    assert (part.part_id, part.content_type, part.kind) == ("1", "message/rfc822", "dropped")
    assert part.drop_reason == "blocked_container"
    assert part.filename.endswith(".eml")
    assert part.size == len(raw) and part.size > 0
    assert part.data is None
    assert result_from_json(json.loads(json.dumps(result_to_json(result)))) == result


@pytest.mark.parametrize("content_type", ["text/plain", "text/html"])
def test_decoded_surrogates_are_replaced_before_json_and_minimal_email(content_type) -> None:
    raw = (
        f"Content-Type: {content_type}; charset=utf-7\r\n".encode()
        + b"Subject: =?utf-7?q?+2AA-?=\r\n\r\n+2AA-"
    )
    result = split_message(raw)
    assert result.body_text == "\ufffd"
    assert result.subject == "\ufffd"
    transport = json.dumps(result_to_json(result), ensure_ascii=False).encode("utf-8")
    restored = result_from_json(json.loads(transport))
    message = BytesParser(policy=policy.default).parsebytes(minimal_email(restored, []))
    assert message.get_content().strip() == "\ufffd"
    assert str(message["Subject"]) == "\ufffd"
    assert restored == result


def test_surrogates_are_replaced_in_external_text_helpers_and_json() -> None:
    assert safe_filename("a\ud800.pdf", "2", "application/pdf") == "a\ufffd.pdf"
    assert safe_filename("=?utf-7?q?+2AA-.pdf?=", "2", "application/pdf") == "\ufffd.pdf"
    result = result_from_json(
        {
            "from_address": "x\ud800@fake.test",
            "subject": "\ud800",
            "subject_undecodable": False,
            "message_id": "\ud800@fake.test",
            "original_from": "x\ud800@fake.test",
            "body_text": "\ud800",
            "parts": [
                {
                    "part_id": "2",
                    "filename": "\ud800.pdf",
                    "content_type": "application/pdf",
                    "size": 1,
                    "kind": "attachment",
                    "drop_reason": None,
                    "data": "YQ==",
                }
            ],
        }
    )
    json.dumps(result_to_json(result), ensure_ascii=False).encode("utf-8")
    emitted = BytesParser(policy=policy.default).parsebytes(minimal_email(result, ["\ud800.pdf"]))
    assert "\ud800" not in emitted.get_content()
    assert "\ufffd.pdf" in emitted.get_content()
    assert emitted["Message-ID"] is None


@pytest.mark.parametrize("wrappers", [32, 33, 34])
def test_multipart_depth_preserves_a_subtree_and_its_sibling(wrappers) -> None:
    subtree = _pdf_mime()
    for index in range(wrappers):
        boundary = f"deep-{index}".encode()
        subtree = (
            b"Content-Type: multipart/mixed; boundary="
            + boundary
            + b"\r\n\r\n--"
            + boundary
            + b"\r\n"
            + subtree
            + b"\r\n--"
            + boundary
            + b"--\r\n"
        )
    raw = (
        b"Content-Type: multipart/mixed; boundary=root\r\n\r\n--root\r\n"
        + subtree
        + b"\r\n--root\r\n"
        + _pdf_mime(disposition=b'attachment; filename="sibling.pdf"')
        + b"\r\n--root--\r\n"
    )
    full = split_message(raw)
    metadata = split_message(raw, include_data=False)
    assert len(full.parts) == 2
    opaque = next(part for part in full.parts if part.content_type == "message/rfc822")
    assert opaque.data and opaque.kind == "attachment"
    assert opaque.part_id == ".".join(["1"] * 32)
    inner = BytesParser(policy=policy.default).parsebytes(opaque.data)
    assert any(
        part.get_payload(decode=True) == fx.PDF_BYTES
        for part in inner.walk()
        if not part.is_multipart()
    )
    sibling = _part(full, "sibling.pdf")
    assert sibling.part_id == "2" and sibling.data == fx.PDF_BYTES
    assert [(p.part_id, p.filename, p.size) for p in full.parts] == [
        (p.part_id, p.filename, p.size) for p in metadata.parts
    ]
    assert all(part.data is None for part in metadata.parts)


@pytest.mark.parametrize("include_data", [True, False])
def test_opaque_forward_serialization_failure_quarantines_original_bytes(include_data) -> None:
    raw = _pdf_mime(disposition=b"attachment; filename*=utf-7''" + b"x" * 100 + b"%2B2AA-.pdf")
    for _ in range(4):
        raw = b"Content-Type: message/rfc822\r\n\r\n" + raw
    result = split_message(raw, include_data=include_data)
    [part] = result.parts
    assert (part.part_id, part.content_type, part.kind) == ("1", "message/rfc822", "dropped")
    assert part.drop_reason == "blocked_container"
    assert part.size == len(raw) and part.size > 0
    assert part.data is None


def test_adversarial_html_scaling_stays_inside_a_generous_cpu_budget() -> None:
    # CPU time, not wall-clock ratios: the old regex needs tens of seconds at 256k, so minutes
    # at 1M. The linear bounded scan takes ~1.3 CPU s for all four inputs on a fast machine and
    # several times that on a slow, power-capped one (a 1.4 GHz mini PC runner under full load
    # overran the 5 s this test once allowed), so the scan gets 30 CPU s. RLIMIT_CPU caps the
    # process's TOTAL CPU time, so the limit sits on top of what startup and imports used.
    code = (
        "import json, resource\n"
        "from app.services.inbound_mail.mime_split import html_to_text\n"
        "used = resource.getrusage(resource.RUSAGE_SELF)\n"
        "budget = int(used.ru_utime + used.ru_stime) + 1 + 30\n"
        "resource.setrlimit(resource.RLIMIT_CPU, (budget, budget))\n"
        "sizes = (16000, 64000, 256000, 1000000)\n"
        "print(json.dumps([len(html_to_text('<' * n)) for n in sizes]))\n"
    )
    process = subprocess.run(  # noqa: S603 - fixed interpreter/code; no shell or user input
        [sys.executable, "-c", code],
        cwd=pathlib.Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert process.returncode == 0
    assert json.loads(process.stdout) == [16000, 20000, 20000, 20000]


@pytest.mark.parametrize(
    ("printed", "expected"),
    [
        ("Monday, September 28, 2026 9:12 PM", datetime.datetime(2026, 9, 28, 21, 12, tzinfo=UTC)),
        ("Mon, Sep 28, 2026 at 9:12 PM", datetime.datetime(2026, 9, 28, 21, 12, tzinfo=UTC)),
        ("Mon, 28 Sep 2026 at 9:12 PM", datetime.datetime(2026, 9, 28, 21, 12, tzinfo=UTC)),
        ("Monday, September 28, 2026 12:12 AM", datetime.datetime(2026, 9, 28, 0, 12, tzinfo=UTC)),
        ("Monday, September 28, 2026 12:12 PM", datetime.datetime(2026, 9, 28, 12, 12, tzinfo=UTC)),
        (
            "28 September 2026 at 09:12:00 BST",
            datetime.datetime(
                2026, 9, 28, 9, 12, tzinfo=datetime.timezone(datetime.timedelta(hours=1))
            ),
        ),
        (
            "September 28, 2026 at 9:12:00 PM PDT",
            datetime.datetime(
                2026, 9, 28, 21, 12, tzinfo=datetime.timezone(datetime.timedelta(hours=-7))
            ),
        ),
        (
            "Monday, September 28, 2026 9:12 PM CEST",
            datetime.datetime(
                2026, 9, 28, 21, 12, tzinfo=datetime.timezone(datetime.timedelta(hours=2))
            ),
        ),
        (
            "Mon, 28 Sep 2026 09:12:00 +0100",
            datetime.datetime(
                2026, 9, 28, 9, 12, tzinfo=datetime.timezone(datetime.timedelta(hours=1))
            ),
        ),
        (
            "Monday, September 28, 2026 9:12 PM +0530",
            datetime.datetime(
                2026,
                9,
                28,
                21,
                12,
                tzinfo=datetime.timezone(datetime.timedelta(hours=5, minutes=30)),
            ),
        ),
        ("Monday, September 28, 2026 9:12 PM XYZ", None),
        ("Mon, 28 Sep 2026 09:12:00 XYZ", None),
        ("Mon, 28 Sep 2026 09:12:00 xyz", None),
    ],
    ids=[
        "outlook-pm",
        "gmail-us-pm",
        "gmail-uk-pm",
        "midnight",
        "noon",
        "bst",
        "pdt",
        "cest",
        "numeric-rfc",
        "numeric-pm",
        "unknown-pm",
        "unknown-rfc",
        "unknown-lowercase",
    ],
)
def test_forward_dates_keep_meridiem_and_explicit_offsets(printed, expected) -> None:
    text = "-----Original Message-----\nFrom: Lab <lab@fake.test>\nSent: " + printed
    assert parse_forward_block(text) == ("lab@fake.test", expected)


@pytest.mark.parametrize("format_name", ["bmp", "webp-vp8", "webp-vp8l", "webp-vp8x"])
@pytest.mark.parametrize("width", [4, 5])
def test_padded_bmp_and_webp_dimensions_control_pixel_filtering(format_name, width) -> None:
    buffer = io.BytesIO()
    if format_name == "bmp":
        Image.new("RGB", (width, 4)).save(buffer, format="BMP")
        content_type = "bmp"
    else:
        mode = "RGBA" if format_name == "webp-vp8x" else "RGB"
        color = (20, 40, 60, 128) if mode == "RGBA" else (20, 40, 60)
        Image.new(mode, (width, 4), color).save(
            buffer, format="WEBP", lossless=format_name == "webp-vp8l"
        )
        content_type = "webp"
        assert (
            buffer.getvalue()[12:16]
            == {"webp-vp8": b"VP8 ", "webp-vp8l": b"VP8L", "webp-vp8x": b"VP8X"}[format_name]
        )
    data = buffer.getvalue() + b"x" * PIXEL_MAX_BYTES
    message = EmailMessage()
    message.set_content("body")
    message.add_attachment(
        data, maintype="image", subtype=content_type, filename="image." + content_type
    )
    raw = message.as_bytes()
    [part] = split_message(raw).parts
    assert part.size == len(data)
    assert part.kind == ("dropped" if width == 4 else "attachment")
    assert part.drop_reason == ("tracking_pixel" if width == 4 else None)
    assert part.data == (None if width == 4 else data)
    [metadata] = split_message(raw, include_data=False).parts
    assert (metadata.part_id, metadata.kind, metadata.drop_reason) == (
        part.part_id,
        part.kind,
        part.drop_reason,
    )
    assert metadata.data is None


@pytest.mark.parametrize("lossless", [True, False])
def test_webp_probes_read_the_header_of_large_frame_chunks(lossless) -> None:
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, format="WEBP", lossless=lossless)
    data = bytearray(buffer.getvalue())
    # Keep the padding inside the first frame chunk and update the declared RIFF length.
    # Probing the first five/ten frame bytes must not require scanning the whole frame.
    frame_size = int.from_bytes(data[16:20], "little")
    data = data[: 20 + frame_size] + b"x" * (128 * 1024)
    data[16:20] = (frame_size + 128 * 1024).to_bytes(4, "little")
    if (frame_size + 128 * 1024) & 1:
        data += b"\x00"
    data[4:8] = (len(data) - 8).to_bytes(4, "little")
    message = EmailMessage()
    message.set_content("body")
    message.add_attachment(bytes(data), maintype="image", subtype="webp", filename="pixel.webp")
    [part] = split_message(message.as_bytes()).parts
    assert (part.kind, part.drop_reason, part.data) == ("dropped", "tracking_pixel", None)


@pytest.mark.parametrize(
    "hidden",
    [
        "<script>if (x < 1) {}</script>",
        '<STYLE>p::before {content: "<";}</StYlE>',
        "<!-- <script>if (x < 1) {}</script> -->",
    ],
    ids=["script-comparator", "style-literal", "comment"],
)
def test_html_raw_text_keeps_clinical_body_through_filing(hidden) -> None:
    visible = "Appointment on 14 October at 10:40."
    message = EmailMessage()
    message.set_content(hidden + "<p>" + visible + "</p>", subtype="html")
    result = split_message(message.as_bytes())
    assert result.body_text == visible
    transported = result_from_json(json.loads(json.dumps(result_to_json(result))))
    emitted = BytesParser(policy=policy.default).parsebytes(minimal_email(transported, []))
    assert emitted.get_content().strip() == visible
    assert "if (x" not in emitted.get_content()


@pytest.mark.parametrize(
    "prefix",
    [
        "<head><style>" + " " * 80000 + "</style></head>",
        "<span></span>" * 10000,
        " " * 80000,
    ],
    ids=["hidden-head", "dense-markup", "visible-whitespace"],
)
def test_html_output_bound_keeps_text_after_large_prefix(prefix) -> None:
    visible = "Haemoglobin 135 g/L"
    message = EmailMessage()
    message.set_content(prefix + "<p>" + visible + "</p>", subtype="html")
    result = split_message(message.as_bytes())
    assert result.body_text == visible
    assert result.parts == []


@pytest.mark.parametrize(
    "subject",
    [
        "Résumé results".encode(),
        b"=?iso-8859-1?q?R=E9sum=E9?= " + "résultats".encode(),
    ],
    ids=["raw-utf8", "mixed-encoded-word"],
)
def test_raw_utf8_subject_survives_transport_and_filing(subject) -> None:
    expected = "Résumé results" if subject.startswith(b"R") else "Résumé résultats"
    raw = b"Subject: " + subject + b"\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nResults"
    result = split_message(raw)
    assert result.subject == expected
    transported = result_from_json(json.loads(json.dumps(result_to_json(result))))
    emitted = BytesParser(policy=policy.default).parsebytes(minimal_email(transported, []))
    assert str(emitted["Subject"]) == expected
    assert "Results" in emitted.get_content()


@pytest.mark.parametrize("offset,comment,hours", [("+0100", "BST", 1), ("-0700", "PDT", -7)])
def test_forward_rfc_dates_keep_offsets_before_comments(offset, comment, hours) -> None:
    printed = f"Mon, 28 Sep 2026 09:12:00 {offset} ({comment})"
    message = EmailMessage()
    message.set_content("-----Original Message-----\nFrom: Lab <lab@fake.test>\nSent: " + printed)
    result = split_message(message.as_bytes())
    expected = datetime.datetime(
        2026, 9, 28, 9, 12, tzinfo=datetime.timezone(datetime.timedelta(hours=hours))
    )
    assert result.original_sent_at == expected
    assert result.original_sent_at.utcoffset() == datetime.timedelta(hours=hours)
    transported = result_from_json(json.loads(json.dumps(result_to_json(result))))
    assert transported.original_sent_at.utcoffset() == datetime.timedelta(hours=hours)


@pytest.mark.parametrize(
    "hidden",
    [
        "<script>hidden</script/>",
        '<style>p{color:red}</style type="text/css">',
    ],
    ids=["script-slash-closer", "style-attribute-closer"],
)
def test_html_permissive_raw_text_closers_keep_results_through_filing(hidden) -> None:
    visible = "Haemoglobin 135 g/L"
    message = EmailMessage()
    message.set_content(hidden + "<p>" + visible + "</p>", subtype="html")
    result = split_message(message.as_bytes())
    assert result.body_text == visible
    transported = result_from_json(json.loads(json.dumps(result_to_json(result))))
    emitted = BytesParser(policy=policy.default).parsebytes(minimal_email(transported, []))
    assert emitted.get_content().strip() == visible


def test_html_empty_conversion_falls_back_to_text_in_unclosed_head() -> None:
    visible = "Haemoglobin 135 g/L"
    message = EmailMessage()
    message.set_content("<head><title></title><p>" + visible + "</p>", subtype="html")
    result = split_message(message.as_bytes())
    assert result.body_text == visible
    transported = result_from_json(json.loads(json.dumps(result_to_json(result))))
    emitted = BytesParser(policy=policy.default).parsebytes(minimal_email(transported, []))
    assert emitted.get_content().strip() == visible


def test_html_keeps_title_and_inserts_block_line_breaks() -> None:
    source = "<title>Report</title><section>First</section><article>Second</article>"
    assert html_to_text(source) == "Report\nFirst\nSecond"


def test_html_unclosed_title_after_cover_note_keeps_lab_text_through_filing() -> None:
    message = EmailMessage()
    message.set_content(
        "<p>Please file.</p><head><title>Report</head><p>Haemoglobin 135 g/L</p>",
        subtype="html",
    )
    result = split_message(message.as_bytes(), include_data=True)
    assert "Please file." in result.body_text
    assert "Report" in result.body_text
    assert "Haemoglobin 135 g/L" in result.body_text
    assert result.parts == []
    transported = result_from_json(
        json.loads(json.dumps(result_to_json(result), ensure_ascii=False).encode("utf-8"))
    )
    assert transported.body_text == result.body_text
    emitted = BytesParser(policy=policy.default).parsebytes(minimal_email(transported, []))
    assert "Haemoglobin 135 g/L" in emitted.get_content()


@pytest.mark.parametrize("tag", ["script", "style"])
@pytest.mark.parametrize("closer", ["", "</{tag}", "</{tag} ", "</other>"])
def test_html_unterminated_raw_text_keeps_lab_text_through_filing(tag, closer) -> None:
    message = EmailMessage()
    message.set_content(
        f"<p>Please file.</p><{tag}>Report &amp; results"
        f"<p>Haemoglobin 135 g/L</p>{closer.format(tag=tag)}",
        subtype="html",
    )
    result = split_message(message.as_bytes(), include_data=True)
    assert "Please file." in result.body_text
    assert "Report & results" in result.body_text
    assert "Haemoglobin 135 g/L" in result.body_text
    assert result.parts == []
    transported = result_from_json(json.loads(json.dumps(result_to_json(result))))
    emitted = BytesParser(policy=policy.default).parsebytes(minimal_email(transported, []))
    assert "Report & results" in emitted.get_content()
    assert "Haemoglobin 135 g/L" in emitted.get_content()


@pytest.mark.parametrize("tag", ["script", "style"])
def test_html_unterminated_raw_text_is_bounded_and_valid_unicode(tag) -> None:
    text = html_to_text(f"<p>Cover</p><{tag}>\ud800&amp;" + "x" * BODY_TEXT_MAX)
    assert text.startswith("Cover \ufffd&")
    assert len(text) == BODY_TEXT_MAX
    text.encode("utf-8")


@pytest.mark.parametrize("tag", ["script", "style"])
@pytest.mark.parametrize(
    "closer", ["", "</{tag}>", "</{tag}/>", "</{tag} foo=bar>", "</{tag}", "</{tag} "]
)
def test_html_eof_flush_keeps_results_after_raw_text_feed_boundary(tag, closer) -> None:
    visible = "Haemoglobin 135 g/L"
    # The first two geometric feeds total 24,576 characters; the final feed can
    # remain pending in HTMLParser until close(), even when it contains a closer.
    ending = closer.format(tag=tag)
    source = f"<p>Please file.</p><{tag}>" + " " * 24576
    if ending.endswith(">"):
        source += ending + f"<p>{visible}</p>"
    else:
        source += f"<p>{visible}</p>" + ending
    assert visible in html_to_text(source)
    message = EmailMessage()
    message.set_content(source, subtype="html", cte="8bit")
    result = split_message(message.as_bytes(), include_data=True)
    assert "Please file." in result.body_text
    assert visible in result.body_text
    assert result.parts == []
    transported = result_from_json(json.loads(json.dumps(result_to_json(result)).encode("utf-8")))
    assert visible in transported.body_text
    emitted = BytesParser(policy=policy.default).parsebytes(minimal_email(transported, []))
    assert visible in emitted.get_content()


def test_seeded_html_markers_survive_conversion_transport_and_filing() -> None:
    """Independent marker provenance catches suppression and EOF/chunk data loss."""
    rng = random.Random(20261001)  # noqa: S311 — seeded test corpus, not crypto
    kinds = ["head", "comment", "script", "style", "whitespace", "markup", "entities"]
    closers = ["</{tag}>", "</{tag}/>", "</{tag} foo=bar>", "</{tag} \n>", "</{tag}\t>"]
    for document in range(300):
        expected: list[str] = []

        def marker(sample: int = document, sentences: list[str] = expected) -> str:
            sentence = (
                f"Haemoglobin {rng.randrange(100, 160)} g/L, sample {sample}:{len(sentences)}."
            )
            sentences.append(sentence)
            return sentence

        pieces = [f"<p>{marker()}</p>"]
        order = rng.sample(kinds, len(kinds))
        stressed = rng.choice(kinds)
        boundary = rng.choice([8192, 24576, 57344]) + rng.randrange(-8, 9)
        for kind in order:
            # Complete markup runs and whitespace cross the feed boundaries;
            # opening/closing delimiters and entities can fall on either side.
            size = (
                max(0, boundary - sum(map(len, pieces))) if kind == stressed else rng.randrange(128)
            )
            padding = rng.choice([" ", "\t", "\n"]) * size
            if kind in {"script", "style"}:
                suppressed = f"Suppressed glucose result {document}:{kind}."
                payload = rng.choice(["if (x < 1) {}", 'p::before {content: "<";}'])
                opening = f"<{kind}>" if rng.randrange(2) else f"<{kind.upper()} foo=bar>"
                closing = rng.choice(closers).format(tag=kind)
                if rng.randrange(2):
                    closing = closing.upper()
                pieces.append(opening + padding + payload + suppressed + closing)
            elif kind == "head":
                pieces.append(f"<head><title>{marker()}</title>" + padding)
                if rng.randrange(2):
                    pieces.append("</head>")
            elif kind == "comment":
                pieces.append("<!-- <script>ignored <style> &amp;" + padding + " -->")
            elif kind == "markup":
                pieces.append('<span data-note="padding"></span>' * (size // 32 + 1))
            elif kind == "entities":
                encoded = marker().replace("H", "&#72;").replace(" ", "&#32;")
                pieces.append(padding + "<div>" + encoded + "</div>")
            else:
                pieces.append(padding)
            pieces.append("<p>" + marker().replace(" ", "&nbsp;") + "</p>")

        tail = rng.choice(["script", "style", "title", "none"])
        if tail != "none":
            padding = " " * rng.choice([0, 8192, 24576, 57344])
            pieces.append(f"<head><{tail}>" + padding + marker().replace(" ", "&nbsp;"))
            pieces.append(f"</head><p>{marker()}</p>")
            # Incomplete closers belong at EOF: subsequent markup could supply
            # a '>' and accidentally turn one into a closed block.
            pieces.append(rng.choice(["", f"</{tail}", f"</{tail} ", "</other>"]))

        source = "".join(pieces)
        raw = b"Content-Type: text/html; charset=utf-8\r\n\r\n" + source.encode("utf-8")
        outputs = {"html_to_text": html_to_text(source)}
        for include_data in (True, False):
            result = split_message(raw, include_data=include_data)
            transported = result_from_json(
                json.loads(json.dumps(result_to_json(result), ensure_ascii=False).encode("utf-8"))
            )
            emitted = BytesParser(policy=policy.default).parsebytes(minimal_email(transported, []))
            assert result.parts == [], (document, include_data)
            if not include_data:
                assert result.body_text == transported.body_text == ""
                continue
            outputs.update(
                {
                    f"split-{include_data}": result.body_text,
                    f"json-{include_data}": transported.body_text,
                    f"minimal_email-{include_data}": emitted.get_content(),
                }
            )
        for stage, output in outputs.items():
            assert all(sentence in output for sentence in expected), (document, stage)
            assert len(output.strip()) <= BODY_TEXT_MAX, (document, stage)

    # Deliberately straddle EVERY geometric feed boundary with both delimiter kinds.
    # Padding targets a position INSIDE a delimiter, rather than next to it.
    for boundary in (8192, 24576, 57344):
        for tag in ("script", "style"):
            for delimiter in ("opening", "closing"):
                before, after = "Clinical marker before.", "Haemoglobin 135 g/L after."
                opening, closing = f"<{tag}>", f"</{tag}>"
                prefix = f"<p>{before}</p>"
                if delimiter == "closing":
                    prefix += opening + "suppressed sentinel"
                source = prefix + " " * (boundary - 2 - len(prefix))
                if delimiter == "opening":
                    source += opening + "suppressed sentinel"
                source += closing + f"<p>{after}</p>"
                for malformed in (
                    "",
                    f'<{tag}>Report </{tag} note="',
                    "<!-- unfinished ",
                    '<div note="',
                ):
                    suffix = "Potassium 4.2 mmol/L final."
                    whole = source + malformed + f"<p>{suffix}</p>"
                    raw = b"Content-Type: text/html; charset=utf-8\r\n\r\n" + whole.encode()
                    result = result_from_json(result_to_json(split_message(raw)))
                    emitted = BytesParser(policy=policy.default).parsebytes(
                        minimal_email(result, [])
                    )
                    for output in (html_to_text(whole), result.body_text, emitted.get_content()):
                        assert all(marker in output for marker in (before, after, suffix))
                        assert len(output.strip()) <= BODY_TEXT_MAX
                    assert split_message(raw, include_data=False).body_text == ""


# --- Executing types the denylist used to miss -------------------------------


@pytest.mark.parametrize(
    ("filename", "content_type"),
    [
        ("calc.wsc", "application/octet-stream"),
        ("payload.sct", "application/octet-stream"),
        ("update.cab", "application/octet-stream"),
        ("patch.msu", "application/octet-stream"),
        ("addin.xla", "application/vnd.ms-excel"),
        ("addin.ppa", "application/vnd.ms-powerpoint"),
        ("query.iqy", "text/plain"),
        ("sheet.slk", "text/plain"),
        ("Documents.library-ms", "application/xml"),
        ("search.searchConnector-ms", "application/xml"),
        ("troubleshoot.diagcab", "application/octet-stream"),
        ("db.mde", "application/octet-stream"),
        ("db.accde", "application/octet-stream"),
        ("clock.gadget", "application/octet-stream"),
        ("app.xbap", "application/octet-stream"),
        ("tool.appref-ms", "application/octet-stream"),
        ("notes.txt", "application/vnd.ms-cab-compressed"),
        ("notes.txt", "text/scriptlet"),
    ],
)
def test_more_executing_types_are_blocked(filename, content_type) -> None:
    from app.services.inbound_mail import type_policy

    assert type_policy.attachment_drop_reason(filename, content_type, b"payload") == "blocked_type"


def test_more_executing_types_are_blocked_inside_zip() -> None:
    import io
    import zipfile

    from app.services.inbound_mail import type_policy

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("readme.txt", "hello")
        archive.writestr("payload.sct", "<scriptlet/>")
    assert type_policy.resolve_zip(buf.getvalue()).drop_reason == "blocked_type"


def test_ordinary_documents_are_still_kept() -> None:
    from app.services.inbound_mail import type_policy

    for name, ctype in (("results.pdf", "application/pdf"), ("letter.docx", "application/zip")):
        assert type_policy.attachment_drop_reason(name, ctype, b"%PDF-1.7") is None


# --- The walk records a bounded number of MIME leaves -----------------------------------


def _many_dropped_parts(n: int) -> bytes:
    parts = b"".join(b"--b\r\nContent-Type: image/gif\r\n\r\n\r\n" for _ in range(n))
    return (
        b"From: a@example.org\r\nSubject: parts\r\nMIME-Version: 1.0\r\n"
        b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n' + parts + b"--b--\r\n"
    )


@pytest.mark.parametrize("include_data", [True, False])
def test_mime_leaves_are_capped_with_one_marker(monkeypatch, include_data) -> None:
    from app.services.inbound_mail.constants import MAX_MIME_PARTS

    leaves = []
    real_leaf = mime_split._leaf

    def counting_leaf(*args, **kwargs):
        leaves.append(1)
        return real_leaf(*args, **kwargs)

    monkeypatch.setattr(mime_split, "_leaf", counting_leaf)
    r = split_message(_many_dropped_parts(MAX_MIME_PARTS * 5), include_data=include_data)
    assert len(r.parts) == MAX_MIME_PARTS + 1
    assert [p.drop_reason for p in r.parts[-1:]] == ["too_many_parts"]
    assert all(p.drop_reason == "tracking_pixel" for p in r.parts[:-1])
    assert len(leaves) == MAX_MIME_PARTS + 1  # the walk stopped at the marker


def test_a_message_under_the_part_cap_is_unchanged() -> None:
    from app.services.inbound_mail.constants import MAX_MIME_PARTS

    r = split_message(_many_dropped_parts(MAX_MIME_PARTS))
    assert len(r.parts) == MAX_MIME_PARTS
    assert all(p.drop_reason == "tracking_pixel" for p in r.parts)


@pytest.mark.asyncio
async def test_sandboxed_split_accepts_the_capped_frame_and_refuses_a_longer_one(
    monkeypatch,
) -> None:
    from app.config import get_settings
    from app.services.inbound_mail import split_sandbox
    from app.services.inbound_mail.constants import MAX_MIME_PARTS

    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    raw = _many_dropped_parts(MAX_MIME_PARTS * 2)
    assert len((await split_sandbox.split_isolated(raw, include_data=True)).parts) == (
        MAX_MIME_PARTS + 1
    )
    frame = result_to_json(split_message(_many_dropped_parts(MAX_MIME_PARTS)))
    frame["parts"] = [
        {**frame["parts"][0], "part_id": str(n)} for n in range(1, MAX_MIME_PARTS + 3)
    ]
    with pytest.raises(ValueError):
        split_sandbox._validate_result(frame, include_data=True)


def test_summary_part_lists_are_bounded_and_legacy_rows_still_read() -> None:
    from types import SimpleNamespace

    from pydantic import ValidationError

    from app.schemas.inbound_mail import InboundSummary, InboxPartOut
    from app.services.inbound_mail.constants import MAX_MIME_PARTS
    from app.services.inbound_mail.process import decrypt_summary

    part = InboxPartOut(
        part_id="1",
        filename="a.gif",
        content_type="image/gif",
        size=0,
        kind="dropped",
        drop_reason="tracking_pixel",
    )
    with pytest.raises(ValidationError):
        InboundSummary(parts=[part] * (MAX_MIME_PARTS + 2))
    legacy = InboundSummary(parts=[part]).model_dump()
    legacy["parts"] = legacy["parts"] * (MAX_MIME_PARTS * 3)
    cipher = SimpleNamespace(decrypt_str=lambda blob, context: json.dumps(legacy, default=str))
    msg = SimpleNamespace(aad_context=lambda column: f"record:x|{column}")
    assert len(decrypt_summary(cipher, msg, b"blob").parts) == MAX_MIME_PARTS + 1
