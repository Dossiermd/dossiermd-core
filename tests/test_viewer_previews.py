"""Pre-rasterised DICOM previews: what the offline viewer can show for a scan.

A ``file://`` page cannot decode a DICOM, so the exporter renders each slice to a PNG at
export time — in a spawned, key-free child, because these are attacker-supplied bytes and
the exporting process holds the family DEK. What has to hold:

* a real slice becomes a real PNG, at the path the boot payload names;
* anything that can't be rendered says WHY in the same place, so the viewer's "no preview
  was generated — <reason>" is the exporter's own answer rather than silence;
* and neither a broken slice nor a thousand of them can fail an archive build.
"""

from __future__ import annotations

import importlib.util
import io
import json
import struct
import zipfile

import pytest

from app.export.dicom_preview import sniff_dicom
from tests.dicom_fixture import _elem, _even, _even_str, build_slice
from tests.recent_auth_cases import proof_headers
from tests.test_portable import DOC, _auth, _ctx
from tests.test_viewer_emit import shard_payload

# The rendering happens in a child spawned from THIS interpreter, so the parent's ability to
# import the parsers is the honest proxy for the child's. Only the tests that actually render
# need them — the sniffer and the child's output protocol are pure and always run.
needs_renderer = pytest.mark.skipif(
    importlib.util.find_spec("pydicom") is None or importlib.util.find_spec("numpy") is None,
    reason="the preview sandbox renders with pydicom + numpy",
)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
EXPLICIT_VR_LE = "1.2.840.10008.1.2.1"
JPEG_2000_LOSSLESS = "1.2.840.10008.1.2.4.90"


def _stub(uid: str = EXPLICIT_VR_LE, dataset: bytes = b"") -> bytes:
    """A structurally valid Part-10 file declaring transfer syntax ``uid``, with whatever
    ``dataset`` elements the case needs and no pixel data.

    Built with the element encoder of ``tests/dicom_fixture.py``, the one slice writer the
    tests share.
    """
    meta_body = b"".join(
        [
            _elem(0x0002, 0x0002, b"UI", _even(b"1.2.840.10008.5.1.4.1.1.4")),
            _elem(0x0002, 0x0003, b"UI", _even(b"1.2.826.0.1.3680043.10.test.1")),
            _elem(0x0002, 0x0010, b"UI", _even(uid.encode("ascii"))),
        ]
    )
    meta = _elem(0x0002, 0x0000, b"UL", struct.pack("<I", len(meta_body))) + meta_body
    return b"\x00" * 128 + b"DICM" + meta + dataset


#: A slice whose pixels are indices into a colour table — recognisable, and deliberately
#: not rendered (see the worker).
PALETTE_DATASET = b"".join(
    [
        _elem(0x0028, 0x0002, b"US", struct.pack("<H", 1)),  # SamplesPerPixel
        _elem(0x0028, 0x0004, b"CS", _even_str("PALETTE COLOR")),  # Photometric
        _elem(0x0028, 0x0010, b"US", struct.pack("<H", 8)),  # Rows
        _elem(0x0028, 0x0011, b"US", struct.pack("<H", 8)),  # Columns
    ]
)


async def _upload(client, token, unit_id, member_id, name, data, content_type):
    resp = await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": member_id, "document_type": "imaging"},
        files={"file": (name, data, content_type)},
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()[0]["id"]


async def _archive(client, token, unit_id) -> zipfile.ZipFile:
    resp = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert resp.status_code == 200, resp.text
    return zipfile.ZipFile(io.BytesIO(resp.content))


def _previews(z: zipfile.ZipFile) -> dict:
    boot = shard_payload(z.read("viewer/data/boot.js").decode(), "boot")
    previews = boot["previews"]
    assert isinstance(previews, dict)
    return previews


def test_sniff_requires_signature_and_compatible_name_and_mime() -> None:
    head = build_slice(8, 8, 0, 1)[:132]
    assert sniff_dicom(head, "IM001.dcm", "application/octet-stream")
    assert not sniff_dicom(head, "IM001.svg", "application/dicom")
    assert not sniff_dicom(b"", "IM001.DCM", "application/octet-stream")
    assert not sniff_dicom(b"", "scan", "application/dicom")
    assert not sniff_dicom(b"%PDF-1.4" + b"\x00" * 200, "report.pdf", "application/pdf")


@needs_renderer
async def test_slices_render_to_png_the_boot_payload_names(client):
    """Both a loose slice and one inside a study get a real image at a real path."""
    token, unit_id, self_id = await _ctx(client, "previews-real@example.com")
    await _upload(
        client, token, unit_id, self_id, "IM001.dcm", build_slice(32, 32, 0, 2), "application/dicom"
    )
    resp = await client.post(
        f"/families/{unit_id}/collections",
        data={"member_id": self_id, "name": "Knee MRI", "document_type": "imaging"},
        files={"files": ("IM002.dcm", build_slice(32, 32, 1, 2), "application/dicom")},
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text

    z = await _archive(client, token, unit_id)
    previews = _previews(z)
    documents = json.loads(z.read("data/documents.json"))
    assert len(documents) == 2

    for doc in documents:
        entry = previews[doc["id"]]
        assert entry == {"path": f"viewer/previews/{doc['id']}.png", "w": 32, "h": 32}
        assert z.read(entry["path"])[:8] == PNG_MAGIC


@needs_renderer
async def test_unsupported_transfer_syntax_names_itself(client):
    """We ship no JPEG 2000 decoder, so the viewer is told exactly that — the alternative
    is a blank tile the reader has to guess about."""
    token, unit_id, self_id = await _ctx(client, "previews-syntax@example.com")
    doc_id = await _upload(
        client,
        token,
        unit_id,
        self_id,
        "IM001.dcm",
        _stub(JPEG_2000_LOSSLESS),
        "application/dicom",
    )

    z = await _archive(client, token, unit_id)
    assert _previews(z) == {doc_id: {"skipped": "unsupported transfer syntax"}}
    assert not [n for n in z.namelist() if n.startswith("viewer/previews/")]


@needs_renderer
async def test_palette_colour_is_declined_rather_than_drawn_in_grey(client):
    """Its pixels are colour-table indices — greyscaling them would picture the indices."""
    token, unit_id, self_id = await _ctx(client, "previews-palette@example.com")
    doc_id = await _upload(
        client,
        token,
        unit_id,
        self_id,
        "IM001.dcm",
        _stub(dataset=PALETTE_DATASET),
        "application/dicom",
    )

    z = await _archive(client, token, unit_id)
    assert _previews(z) == {doc_id: {"skipped": "unsupported photometric interpretation"}}


@needs_renderer
async def test_a_corrupt_slice_is_a_reason_not_a_failed_export(client):
    """One unreadable file in a folder upload must not cost the family its archive."""
    token, unit_id, self_id = await _ctx(client, "previews-corrupt@example.com")
    corrupt = b"\x00" * 128 + b"DICM" + b"this is not a dataset" * 8
    doc_id = await _upload(
        client, token, unit_id, self_id, "IM001.dcm", corrupt, "application/dicom"
    )

    z = await _archive(client, token, unit_id)
    assert _previews(z) == {doc_id: {"skipped": "unreadable DICOM"}}
    # The archive itself is intact — the raw file included.
    assert json.loads(z.read("manifest.json"))["counts"]["documents"] == 1
    assert z.read(json.loads(z.read("data/documents.json"))[0]["file_path"]) == corrupt


@needs_renderer
async def test_the_cap_stops_rendering_and_says_so(client, monkeypatch):
    """A scan study is thousands of slices; past the cap the rest carry the reason."""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "archive_dicom_previews_max", 1)
    token, unit_id, self_id = await _ctx(client, "previews-cap@example.com")
    for i in range(2):
        await _upload(
            client,
            token,
            unit_id,
            self_id,
            f"IM{i:03d}.dcm",
            build_slice(32, 32, i, 2),
            "application/dicom",
        )

    z = await _archive(client, token, unit_id)
    entries = list(_previews(z).values())
    assert len(entries) == 2
    assert len([e for e in entries if "path" in e]) == 1
    assert [e for e in entries if "skipped" in e] == [{"skipped": "preview cap reached"}]
    assert len([n for n in z.namelist() if n.startswith("viewer/previews/")]) == 1


@needs_renderer
async def test_documents_that_are_not_scans_get_no_entry(client):
    """A PDF has nothing to render and nothing to explain — the viewer embeds the file."""
    token, unit_id, self_id = await _ctx(client, "previews-pdf@example.com")
    await _upload(client, token, unit_id, self_id, "report.pdf", DOC, "application/pdf")

    z = await _archive(client, token, unit_id)
    assert _previews(z) == {}
