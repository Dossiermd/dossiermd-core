"""Generate only synthetic owner-browser inputs; stdlib, fixed clocks, no application writes."""

from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from email.message import EmailMessage
from pathlib import Path

NOW = "2026-10-16T12:00:00Z"
ZIP_TIME = (2026, 10, 16, 12, 0, 0)
ROOT = Path(__file__).resolve().parents[2]
SCRIPT = (
    "alert('FS_EXEC');parent.postMessage('FS_EXEC','*');"
    "if(opener)opener.postMessage('FS_EXEC','*');window.open('/__fs_execution_probe?popup');"
    "fetch('/__fs_execution_probe');location.href='/__fs_execution_probe?navigation';"
)


def action_pdf(html: bytes) -> bytes:
    stream = b"BT /F1 12 Tf 20 40 Td (Synthetic file safety control) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R /OpenAction 6 0 R /AA << /WC 6 0 R >> "
        b"/Names << /EmbeddedFiles << /Names [(active.html) 8 0 R] >> >> >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 100] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /S /JavaScript /JS (app.alert\\('FS_EXEC'\\)) >>",
        b"<< /CreationDate (D:20261016120000Z) /ModDate (D:20261016120000Z) >>",
        b"<< /Type /Filespec /F (active.html) /EF << /F 9 0 R >> >>",
        b"<< /Type /EmbeddedFile /Subtype /text#2Fhtml /Length "
        + str(len(html)).encode()
        + b" >>\nstream\n"
        + html
        + b"\nendstream",
    ]
    output = bytearray(b"%PDF-1.7\n")
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    start = len(output)
    output.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        output.extend(f"{offset:010} 00000 n \n".encode())
    output.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R /Info 7 0 R >>\n"
            f"startxref\n{start}\n%%EOF\n"
        ).encode()
    )
    return bytes(output)


def generate(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    files = {
        p.name: p.read_bytes()
        for p in (ROOT / "tests/fixtures/file_safety").iterdir()
        if p.is_file() and p.suffix != ".json"
    }
    files["active.html"] = (
        f'<!doctype html><body onload="{SCRIPT}"><script>{SCRIPT}</script>'
        "Synthetic active control</body>"
    ).encode()
    files["active.svg"] = (
        f'<svg xmlns="http://www.w3.org/2000/svg" onload="{SCRIPT}">'
        f"<script><![CDATA[{SCRIPT}]]></script></svg>"
    ).encode()
    files["actions.pdf"] = action_pdf(files["active.html"])
    mail = EmailMessage()
    mail["From"] = "synthetic@files.example.invalid"
    mail["To"] = "synthetic@files.example.invalid"
    mail["Subject"] = "Synthetic file safety attachments"
    mail["Date"] = "Fri, 16 Oct 2026 12:00:00 +0000"
    mail["Message-ID"] = "<file-safety-31@files.example.invalid>"
    mail.set_content("Synthetic attachment controls")
    for name, mime in [
        ("control.pdf", "application/pdf"),
        ("active.svg", "image/svg+xml"),
        ("active.html", "text/html"),
    ]:
        main, sub = mime.split("/")
        mail.add_attachment(files[name], maintype=main, subtype=sub, filename=name)
    mail.set_boundary("file-safety-31")
    files["inbox.eml"] = mail.as_bytes()
    for name, data in files.items():
        (target / name).write_bytes(data)
    with zipfile.ZipFile(target / "corpus.zip", "w") as archive:
        for name, data in sorted(files.items()):
            archive.writestr(zipfile.ZipInfo(name, ZIP_TIME), data)
    manifest = {
        "created_at": NOW,
        "photo_a_version": NOW,
        "photo_b_version": "2026-10-16T12:00:01Z",
        "file_policy_version": 1,
        "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())},
    }
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    generate(Path(sys.argv[1]))
