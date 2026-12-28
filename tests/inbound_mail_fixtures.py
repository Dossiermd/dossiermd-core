# tests/inbound_mail_fixtures.py
"""Raw-email builders for the Email-in tests (the receiving and filing tests share them).

Every builder is keyword-only, returns RFC 822 ``bytes``, stamps a FRESH ``Message-ID`` (two
deliveries in one test are never deduplicated) and carries no DKIM signature (so classifying
them never touches DNS). Change a builder's shape only together with every test using it.
"""

from __future__ import annotations

import datetime
import io
import struct
import zipfile
import zlib
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid

TO = "maya-abcdefghjkmn@in.test"
SENDER = "maya@example.com"
PDF_BYTES = (
    b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
    b"2 0 obj\n<< /Type /Pages /Kids [] /Count 0 >>\nendobj\n"
    b"trailer\n<< /Root 1 0 R >>\n%%EOF\n"
)
_DATE = datetime.datetime(2026, 9, 29, 10, 0, tzinfo=datetime.UTC)
_LAB_DATE = datetime.datetime(2026, 9, 28, 9, 12, tzinfo=datetime.UTC)

GMAIL_FORWARD_BODY = (
    "FYI — my results\n\n"
    "---------- Forwarded message ---------\n"
    "From: Quest Diagnostics <results@quest.example>\n"
    "Date: Mon, 28 Sept 2026 at 09:12\n"
    "Subject: Your lab results\n"
    "To: <maya@example.com>\n\n"
    "Dear Maya Smith,\nYour results are attached.\n"
)
OUTLOOK_FORWARD_BODY = (
    "Please file.\n\n"
    "________________________________\n"
    "From: Dr Patel <patel@clinic.example>\n"
    "Sent: Monday, September 28, 2026 9:12 AM\n"
    "To: Maya Smith <maya@example.com>\n"
    "Subject: Appointment letter\n\n"
    "Your appointment letter is attached.\n"
)
APPLE_FORWARD_BODY = (
    "\n\nBegin forwarded message:\n\n"
    "From: Clinic Desk <desk@clinic.example>\n"
    "Subject: Your appointment\n"
    "Date: 28 September 2026 at 09:12:00 BST\n"
    "To: Maya <maya@example.com>\n\n"
    "Your appointment is on 14 October at 10:40.\n"
)


def png_bytes(width: int = 1, height: int = 1, *, pad: int = 0) -> bytes:
    """A valid greyscale PNG; ``pad`` adds a tEXt chunk to reach a size threshold."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    rows = b"".join(b"\x00" + b"\x80" * width for _ in range(height))
    out = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(rows))
    if pad:
        out += chunk(b"tEXt", b"pad\x00" + b"x" * pad)
    return out + chunk(b"IEND", b"")


def _message(
    *,
    sender: str,
    to: str,
    subject: str,
    body: str,
    html: str | None = None,
    date: datetime.datetime | None = None,
) -> EmailMessage:
    m = EmailMessage()
    m["From"] = sender
    m["To"] = to
    m["Subject"] = subject
    m["Date"] = format_datetime(date or _DATE)
    m["Message-ID"] = make_msgid(domain="example.com")
    m.set_content(body)
    if html is not None:
        m.add_alternative(html, subtype="html")
    return m


def _attach(
    m: EmailMessage,
    data: bytes,
    content_type: str,
    filename: str | None = None,
    *,
    inline: bool = False,
    cid: str | None = None,
) -> None:
    maintype, subtype = content_type.split("/", 1)
    kwargs: dict[str, str] = {}
    if filename is not None:
        kwargs["filename"] = filename
    if inline:
        kwargs["disposition"] = "inline"
    if cid is not None:
        kwargs["cid"] = cid
    m.add_attachment(data, maintype=maintype, subtype=subtype, **kwargs)


# --- the builders filing relies on --------------------------------------------------------------


def plain_trusted_forward(
    *,
    sender: str = SENDER,
    to: str = TO,
    subject: str = "Fwd: hello",
    body: str = "Please file this.",
) -> bytes:
    return _message(sender=sender, to=to, subject=subject, body=body).as_bytes()


def forward_with_text_attachment(
    *,
    sender: str = SENDER,
    to: str = TO,
    subject: str = "Fwd: Your results",
    body: str = "See attached.",
    filename: str = "results.txt",
    text: str = "Haemoglobin 135 g/L\nHbA1c 42 mmol/mol\n",
) -> bytes:
    m = _message(sender=sender, to=to, subject=subject, body=body)
    _attach(m, text.encode("utf-8"), "text/plain", filename)
    return m.as_bytes()


def _lab_message(*, pdf_name: str) -> EmailMessage:
    inner = _message(
        sender="Quest Diagnostics <results@quest.example>",
        to=SENDER,
        subject="Your lab results",
        body="Dear Maya Smith, your results are attached.",
        date=_LAB_DATE,
    )
    _attach(inner, PDF_BYTES, "application/pdf", pdf_name)
    return inner


def forward_as_attachment(*, sender: str = SENDER, to: str = TO) -> bytes:
    """Outlook-style "Forward as attachment": the lab's email is a message/rfc822 part."""
    outer = _message(sender=sender, to=to, subject="Fwd: Your lab results", body="Forwarding.")
    outer.add_attachment(_lab_message(pdf_name="results.pdf"))
    return outer.as_bytes()


def forward_as_attachment_nested(*, sender: str = SENDER, to: str = TO) -> bytes:
    """An Outlook forward-as-attachment of a Gmail inline forward that itself carries the
    lab's email as an attachment: the real PDF (inner-results.pdf) is two message/rfc822
    levels down, at part id 2.2.2."""
    middle = _message(
        sender="Maya <maya@example.com>",
        to="sam@example.com",
        subject="Fwd: Your lab results",
        body="---------- Forwarded message ---------\nSee the attached email.",
    )
    middle.add_attachment(_lab_message(pdf_name="inner-results.pdf"))
    outer = _message(
        sender=sender, to=to, subject="FW: Fwd: Your lab results", body="See the attached email."
    )
    outer.add_attachment(middle)
    return outer.as_bytes()


def ics_text(
    *,
    method: str,
    uid: str,
    dtstart: str,
    tzid: str | None,
    summary: str = "Asthma review",
    location: str = "Clinic B",
    status: str | None = None,
    extra: tuple[str, ...] = (),
) -> bytes:
    start = f"DTSTART;TZID={tzid}:{dtstart}" if tzid else f"DTSTART:{dtstart}"
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Clinic//Booking//EN",
        f"METHOD:{method}",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        "SEQUENCE:0",
        "DTSTAMP:20260929T100000Z",
        start,
        f"SUMMARY:{summary}",
        f"LOCATION:{location}",
        "ORGANIZER;CN=Dr Patel:mailto:bookings@clinic.example",
    ]
    if status:
        lines.append(f"STATUS:{status}")
    lines += extra
    lines += ["END:VEVENT", "END:VCALENDAR", ""]
    return "\r\n".join(lines).encode()


def ics_request(
    *,
    sender: str = SENDER,
    to: str = TO,
    uid: str = "appt-1@clinic.example",
    dtstart: str = "20261014T093000",
    tzid: str | None = "Europe/London",
    summary: str = "Asthma review",
    location: str = "Clinic B",
    extra: tuple[str, ...] = (),
) -> bytes:
    m = _message(sender=sender, to=to, subject="Appointment booked", body="Invite attached.")
    data = ics_text(
        method="REQUEST",
        uid=uid,
        dtstart=dtstart,
        tzid=tzid,
        summary=summary,
        location=location,
        extra=extra,
    )
    _attach(m, data, "text/calendar", "invite.ics")
    return m.as_bytes()


def ics_cancel(
    *,
    sender: str = SENDER,
    to: str = TO,
    uid: str = "appt-1@clinic.example",
    dtstart: str = "20261014T093000",
    tzid: str | None = "Europe/London",
    extra: tuple[str, ...] = (),
) -> bytes:
    m = _message(sender=sender, to=to, subject="Appointment cancelled", body="Cancelled.")
    data = ics_text(
        method="CANCEL", uid=uid, dtstart=dtstart, tzid=tzid, status="CANCELLED", extra=extra
    )
    _attach(m, data, "text/calendar", "cancel.ics")
    return m.as_bytes()


def password_pdf_bytes(password: str = "secret") -> bytes:
    import pikepdf

    pdf = pikepdf.new()
    pdf.add_blank_page()
    buf = io.BytesIO()
    pdf.save(buf, encryption=pikepdf.Encryption(owner="owner-" + password, user=password))
    return buf.getvalue()


def password_pdf_forward(
    *, sender: str = SENDER, to: str = TO, password: str = "secret", pdf_name: str = "locked.pdf"
) -> bytes:
    m = _message(sender=sender, to=to, subject="Fwd: results", body="Locked results attached.")
    _attach(m, password_pdf_bytes(password), "application/pdf", pdf_name)
    return m.as_bytes()


# --- the MIME corpus ---------------------------------------------------------------


def gmail_inline_forward(*, sender: str = SENDER, to: str = TO) -> bytes:
    m = _message(sender=sender, to=to, subject="Fwd: Your lab results", body=GMAIL_FORWARD_BODY)
    _attach(m, PDF_BYTES, "application/pdf", "results.pdf")
    return m.as_bytes()


def outlook_inline_forward(*, sender: str = SENDER, to: str = TO) -> bytes:
    m = _message(sender=sender, to=to, subject="FW: Appointment letter", body=OUTLOOK_FORWARD_BODY)
    _attach(m, PDF_BYTES, "application/pdf", "letter.pdf")
    return m.as_bytes()


def apple_mail_forward(*, sender: str = SENDER, to: str = TO) -> bytes:
    return _message(
        sender=sender, to=to, subject="Fwd: Your appointment", body=APPLE_FORWARD_BODY
    ).as_bytes()


def with_tracking_pixel(*, sender: str = SENDER, to: str = TO) -> bytes:
    m = _message(
        sender=sender,
        to=to,
        subject="Newsletter",
        body="Hello",
        html='<p>Hello</p><img src="cid:pixel@example.com">',
    )
    _attach(m, png_bytes(1, 1), "image/png", inline=True, cid="<pixel@example.com>")
    return m.as_bytes()


def with_cid_logo(*, sender: str = SENDER, to: str = TO) -> bytes:
    m = _message(
        sender=sender,
        to=to,
        subject="Your results",
        body="Results attached.",
        html='<img src="cid:logo@example.com"><p>Results attached.</p>',
    )
    _attach(
        m,
        png_bytes(120, 40, pad=5_000),
        "image/png",
        "logo.png",
        inline=True,
        cid="<logo@example.com>",
    )
    _attach(m, PDF_BYTES, "application/pdf", "results.pdf")
    return m.as_bytes()


def with_large_inline_image(*, sender: str = SENDER, to: str = TO) -> bytes:
    m = _message(
        sender=sender,
        to=to,
        subject="Photo of my letter",
        body="See the photo.",
        html='<img src="cid:scan@example.com">',
    )
    _attach(
        m,
        png_bytes(800, 600, pad=60_000),
        "image/png",
        "scan.png",
        inline=True,
        cid="<scan@example.com>",
    )
    return m.as_bytes()


def smime_signed(*, sender: str = SENDER, to: str = TO) -> bytes:
    m = _message(sender=sender, to=to, subject="Signed", body="Signed mail.")
    _attach(m, PDF_BYTES, "application/pdf", "results.pdf")
    _attach(m, b"0\x82\x01\x00" + b"\x00" * 256, "application/pkcs7-signature", "smime.p7s")
    return m.as_bytes()


def with_vcard(*, sender: str = SENDER, to: str = TO) -> bytes:
    m = _message(sender=sender, to=to, subject="Contact", body="Card attached.")
    card = b"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Dr Patel\r\nEND:VCARD\r\n"
    _attach(m, card, "text/vcard", "contact.vcf")
    return m.as_bytes()


def zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.pdf", PDF_BYTES)
    return buf.getvalue()


def with_zip(*, sender: str = SENDER, to: str = TO) -> bytes:
    m = _message(sender=sender, to=to, subject="Zipped", body="Zip attached.")
    _attach(m, zip_bytes(), "application/zip", "results.zip")
    return m.as_bytes()


def encoded_filenames(*, to: str = TO) -> bytes:
    """Hand-built: an RFC 2047 encoded-word subject and filename, and an RFC 2231 filename."""
    mid = make_msgid(domain="example.com")
    return (
        f"From: maya@example.com\r\nTo: {to}\r\nMessage-ID: {mid}\r\n"
        "Subject: =?UTF-8?B?QmVmdW5kIGbDvHIgTWF5YQ==?=\r\n"
        "Date: Tue, 29 Sep 2026 10:00:00 +0000\r\n"
        "MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=XX\r\n\r\n"
        "--XX\r\nContent-Type: text/plain\r\n\r\nhi\r\n"
        "--XX\r\nContent-Type: application/pdf\r\n"
        'Content-Disposition: attachment; filename="=?UTF-8?B?QmVmdW5kX8OcYmVyc2ljaHQucGRm?="\r\n'
        "Content-Transfer-Encoding: base64\r\n\r\nJVBERi0=\r\n"
        "--XX\r\nContent-Type: application/pdf\r\n"
        "Content-Disposition: attachment; filename*=UTF-8''Blutbild_M%C3%A4rz.pdf\r\n"
        "Content-Transfer-Encoding: base64\r\n\r\nJVBERi0=\r\n--XX--\r\n"
    ).encode()


def path_traversal_filename(*, sender: str = SENDER, to: str = TO) -> bytes:
    m = _message(sender=sender, to=to, subject="Odd names", body="Files.")
    _attach(m, PDF_BYTES, "application/pdf", "../../etc/passwd")
    _attach(m, PDF_BYTES, "application/pdf", "..\\..\\windows\\evil.pdf")
    _attach(m, PDF_BYTES, "application/pdf")  # no filename at all → part 4
    return m.as_bytes()


def deeply_nested(*, sender: str = SENDER, to: str = TO, depth: int = 5) -> bytes:
    message = _message(sender="lab@example.org", to=SENDER, subject="deep", body="deep")
    _attach(message, PDF_BYTES, "application/pdf", "deep.pdf")
    for level in range(depth):
        wrapper = _message(
            sender=sender, to=to, subject=f"Fwd level {level + 1}", body=f"level {level + 1}"
        )
        wrapper.add_attachment(message)
        message = wrapper
    return message.as_bytes()


def many_attachments(*, sender: str = SENDER, to: str = TO, n: int = 25) -> bytes:
    m = _message(sender=sender, to=to, subject="Lots", body="Many files.")
    for i in range(n):
        _attach(m, PDF_BYTES, "application/pdf", f"file-{i:02d}.pdf")
    return m.as_bytes()


def malformed() -> bytes:
    return (
        f"Message-ID: {make_msgid(domain='example.com')}\r\n".encode()
        + b"From: <<<\r\nContent-Type: multipart/mixed; boundary=\r\n\r\n--\r\ngarbage\x00\xff\r\n"
    )


def html_only(*, sender: str = SENDER, to: str = TO) -> bytes:
    m = EmailMessage()
    m["From"] = sender
    m["To"] = to
    m["Subject"] = "Appointment"
    m["Message-ID"] = make_msgid(domain="example.com")
    m.set_content(
        "<html><head><style>p{color:red}</style></head><body>"
        "<p>Your <b>appointment</b> is on 14&nbsp;October.</p><script>alert(1)</script>"
        "</body></html>",
        subtype="html",
    )
    return m.as_bytes()
