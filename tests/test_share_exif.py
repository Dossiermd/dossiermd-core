"""Photos leave third-party egress without location/device metadata.

A document uploaded as a phone photo is stored byte for byte, EXIF (GPS, time, device)
included. Every byte a THIRD PARTY receives is cleaned at full resolution in the same format:
a document share link (single file and collection ZIP) and the public API download. The
stored original, and the person's own download, stay exactly as uploaded. An image that
cannot be cleaned is never served with its metadata. Anything that is not an image passes
through byte for byte.
"""

from __future__ import annotations

import io
import uuid
import zipfile
from pathlib import Path

import pytest
from PIL import Image, ImageOps, PngImagePlugin

from tests.capability_helpers import HandleStore, auth, link_token, open_handle, register

XMP = '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF><rdf:Description/></rdf:RDF></x:xmpmeta>'
PDF = b"%PDF-1.4 a scanned referral letter, never an image"
MAKE = "TestPhoneMaker"
# A real HEIC with EXIF (GPS, make, model), an XMP packet and a thumbnail.
PHONE_HEIC = (Path(__file__).parent / "fixtures" / "phone_photo_gps.heic").read_bytes()
# A HEIC brand with no picture structure behind it: an image we cannot clean.
BROKEN_HEIC = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 64 + b"GPS-in-here"


def gps_jpeg(width: int = 64, height: int = 32, orientation: int = 1) -> bytes:
    """A phone photo: GPS, make/model, orientation, a comment and an XMP packet."""
    image = Image.new("RGB", (width, height), (200, 30, 30))
    image.paste((30, 30, 200), (0, 0, width // 4, height))  # asymmetric: rotation shows
    exif = Image.Exif()
    exif[0x010F] = MAKE
    exif[0x0110] = "Model X"
    exif[0x0112] = orientation
    exif[0x8825] = {1: "N", 2: (51.0, 30.0, 0.0), 3: "W", 4: (0.0, 7.0, 0.0)}
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", exif=exif, comment=b"taken at home", xmp=XMP.encode())
    return buffer.getvalue()


def xmp_png(width: int = 48, height: int = 24) -> bytes:
    """A screenshot-style PNG with text chunks, an XMP packet and an eXIf chunk."""
    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "taken at home")
    info.add_itxt("XML:com.adobe.xmp", XMP)
    exif = Image.Exif()
    exif[0x010F] = MAKE
    buffer = io.BytesIO()
    Image.new("RGBA", (width, height), (10, 200, 10, 255)).save(
        buffer, format="PNG", pnginfo=info, exif=exif
    )
    return buffer.getvalue()


def assert_metadata_free(data: bytes, original: bytes, fmt: str) -> None:
    """The served bytes carry no EXIF/GPS/XMP/comment and keep the format and the upright size."""
    from parser_runner.file_previews import metadata_free

    assert data != original
    served = Image.open(io.BytesIO(data))
    source = Image.open(io.BytesIO(original))
    assert served.format == source.format
    # Same pixels on screen: orientation applied, so the upright size is kept.
    assert served.size == ImageOps.exif_transpose(source).size
    assert not served.getexif()
    assert not served.getexif().get_ifd(0x8825)
    for marker in (MAKE.encode(), b"Exif\x00\x00", b"xmpmeta", b"taken at home"):
        assert marker not in data
    assert metadata_free(data, fmt)


@pytest.fixture
def store():
    from app.deps import get_redis
    from app.main import app

    handles = HandleStore()
    app.dependency_overrides[get_redis] = lambda: handles
    return handles


@pytest.fixture
def local_admission_evidence(request, monkeypatch):
    if request.config.getoption("--require-security-foundation"):
        return None  # The strict session's own passing-node recorder stays installed.
    from tests.route_policy_evidence import AdmissionEvidence

    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    return evidence


def assert_strip_admitted(evidence, request, method: str, path: str) -> None:
    """The reviewed parser controls ran for this exact operation (route-policy evidence)."""
    if evidence is None:
        return
    from scripts.route_policy import OperationKey

    observed = evidence.observations[request.node.nodeid]
    for control in ("parser.admission", "parser.image_strip"):
        assert ("api", control, OperationKey(method, path)) in observed
    assert not evidence.violations


def _h(handle: str) -> dict[str, str]:
    return {"X-Capability-Handle": handle}


async def _upload(client, token: str, unit: str, me: str, name: str, data: bytes, mime: str):
    uploaded = await client.post(
        f"/families/{unit}/documents",
        data={"member_id": me, "document_type": "other"},
        files={"file": (name, data, mime)},
        headers=auth(token),
    )
    assert uploaded.status_code == 201, uploaded.text
    return uploaded.json()[0]["id"]


async def _shared(client, name: str, data: bytes, mime: str) -> dict:
    token, unit, me = await register(client, f"exif-{uuid.uuid4().hex[:8]}@example.com")
    doc = await _upload(client, token, unit, me, name, data, mime)
    link = await client.post(
        f"/families/{unit}/documents/{doc}/share-links",
        json={"expires_in_days": 7, "password_protect": False},
        headers=auth(token),
    )
    assert link.status_code == 201, link.text
    return {"token": token, "unit": unit, "doc": doc, "link": link_token(link.json()["url"])}


async def _share_content(client, case: dict) -> object:
    handle = await open_handle(client, "document", case["link"])
    return await client.post(
        "/capabilities/document/content", json={"download": False}, headers=_h(handle)
    )


async def _pat(client, token: str) -> str:
    from tests.capability_helpers import PASSWORD

    minted = await client.post(
        "/me/api-tokens",
        json={"name": "exif", "scopes": ["documents:read"], "current_password": PASSWORD},
        headers=auth(token),
    )
    assert minted.status_code == 201, minted.text
    return minted.json()["token"]


# --- share link: single document -------------------------------------------------------------


@pytest.mark.security_foundation
async def test_share_link_photo_is_served_without_gps_exif(
    client, store, local_admission_evidence, request
):
    original = gps_jpeg(orientation=6)
    case = await _shared(client, "photo.jpg", original, "image/jpeg")

    response = await _share_content(client, case)
    assert response.status_code == 200, response.text
    assert_strip_admitted(
        local_admission_evidence, request, "POST", "/capabilities/document/content"
    )
    assert_metadata_free(response.content, original, "jpeg")
    # The rotated tag is applied, not dropped: a 64x32 sensor image tagged 6 shows 32x64.
    assert Image.open(io.BytesIO(response.content)).size == (32, 64)
    # Per-route rules are unchanged: inline safelist type, sandbox CSP, no-store.
    assert response.headers["content-type"].startswith("image/jpeg")
    assert response.headers["content-disposition"].startswith("inline")
    assert response.headers["cache-control"] == "no-store"
    assert "sandbox" in response.headers["content-security-policy"]

    # The stored original is untouched: the person's own download is the uploaded file.
    own = await client.get(
        f"/families/{case['unit']}/documents/{case['doc']}/content", headers=auth(case["token"])
    )
    assert own.status_code == 200, own.text
    assert own.content == original


async def test_share_link_png_loses_text_xmp_and_exif_chunks(client, store):
    original = xmp_png()
    case = await _shared(client, "screenshot.png", original, "image/png")
    response = await _share_content(client, case)
    assert response.status_code == 200, response.text
    assert_metadata_free(response.content, original, "png")
    assert response.headers["content-type"].startswith("image/png")


def assert_heic_metadata_free(data: bytes) -> None:
    from parser_runner.file_previews import metadata_free

    assert data[4:12] == b"ftypheic"
    for marker in (MAKE.encode(), b"Exif", b"xmpmeta", b"mime", b"thmb"):
        assert marker in PHONE_HEIC
        assert marker not in data
    assert metadata_free(data, "heif")


def assert_named_heic(response, doc: str) -> None:
    """A photo the computer opens as one, but never drawn by the browser itself."""
    assert response.headers["content-type"] == "image/heic"
    assert response.headers["content-disposition"].startswith(f'attachment; filename="{doc}.heic"')


async def test_heic_photo_leaves_without_gps_on_every_third_party_path(client, store):
    """Share link, collection ZIP and public API; the person's own download is the original."""
    case = await _shared(client, "photo.heic", PHONE_HEIC, "image/heic")
    shared = await _share_content(client, case)
    assert shared.status_code == 200, shared.text
    assert shared.headers["cache-control"] == "no-store"
    assert_heic_metadata_free(shared.content)
    assert_named_heic(shared, case["doc"])

    pat = await _pat(client, case["token"])
    api = await client.get(f"/api/v1/documents/{case['doc']}/content", headers=auth(pat))
    assert api.status_code == 200, api.text
    assert api.content == shared.content
    assert_named_heic(api, case["doc"])

    own = await client.get(
        f"/families/{case['unit']}/documents/{case['doc']}/content", headers=auth(case["token"])
    )
    assert own.status_code == 200 and own.content == PHONE_HEIC
    assert_named_heic(own, case["doc"])

    token, unit, me = await register(client, f"exifc-{uuid.uuid4().hex[:8]}@example.com")
    created = await client.post(
        f"/families/{unit}/collections",
        data={"member_id": me, "name": "Visit", "document_type": "other"},
        files=[
            ("files", ("a.pdf", PDF, "application/pdf")),
            ("files", ("b.heic", PHONE_HEIC, "image/heic")),
        ],
        headers=auth(token),
    )
    assert created.status_code == 201, created.text
    link = await client.post(
        f"/families/{unit}/collections/{created.json()['id']}/share-links",
        json={"expires_in_days": 7, "password_protect": False},
        headers=auth(token),
    )
    handle = await open_handle(client, "document", link_token(link.json()["url"]))
    response = await client.post("/capabilities/document/content", json={}, headers=_h(handle))
    assert response.status_code == 200, response.text
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    members = [archive.read(name) for name in archive.namelist()]
    assert PDF in members and shared.content in members and len(members) == 2
    assert sorted(name.rpartition(".")[2] for name in archive.namelist()) == ["heic", "pdf"]


@pytest.mark.parametrize("fmt", ["jpeg", "heif"])
async def test_share_link_serves_a_50_megapixel_photo_without_metadata(client, store, fmt):
    """Phone sensors sold as 50 megapixels save up to 8192 x 6144, which is 50.3 million."""
    from parser_runner.file_previews import metadata_free
    from tests.test_heif_strip import SECRET, SLICE, build, picture

    if fmt == "jpeg":
        original, name, mime = gps_jpeg(8192, 6144), "photo.jpg", "image/jpeg"
    else:
        original = build({1: (b"hvc1", SLICE, picture(8192, 6144))}, extra=(SECRET,))
        name, mime = "photo.heic", "image/heic"
    response = await _share_content(client, await _shared(client, name, original, mime))
    assert response.status_code == 200, response.text
    assert metadata_free(response.content, fmt)
    for marker in (MAKE.encode(), b"Exif", b"xmpmeta", b"taken at home"):
        assert marker not in response.content
    if fmt == "jpeg":
        assert Image.open(io.BytesIO(response.content)).size == (8192, 6144)


async def test_share_link_pdf_is_byte_identical(client, store):
    case = await _shared(client, "letter.pdf", PDF, "application/pdf")
    response = await _share_content(client, case)
    assert response.status_code == 200, response.text
    assert response.content == PDF


# --- share link: collection ZIP --------------------------------------------------------------


@pytest.mark.security_foundation
async def test_share_link_collection_zip_photos_have_no_gps_exif(
    client, store, local_admission_evidence, request
):
    token, unit, me = await register(client, f"exifz-{uuid.uuid4().hex[:8]}@example.com")
    photo, png = gps_jpeg(), xmp_png()
    created = await client.post(
        f"/families/{unit}/collections",
        data={"member_id": me, "name": "Visit", "document_type": "other"},
        files=[
            ("files", ("a-photo.jpg", photo, "image/jpeg")),
            ("files", ("b-letter.pdf", PDF, "application/pdf")),
            ("files", ("c-screen.png", png, "image/png")),
        ],
        headers=auth(token),
    )
    assert created.status_code == 201, created.text
    link = await client.post(
        f"/families/{unit}/collections/{created.json()['id']}/share-links",
        json={"expires_in_days": 7, "password_protect": False},
        headers=auth(token),
    )
    assert link.status_code == 201, link.text
    handle = await open_handle(client, "document", link_token(link.json()["url"]))
    response = await client.post("/capabilities/document/content", json={}, headers=_h(handle))
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert_strip_admitted(
        local_admission_evidence, request, "POST", "/capabilities/document/content"
    )

    archive = zipfile.ZipFile(io.BytesIO(response.content))
    members = {name.rsplit(".", 1)[1]: archive.read(name) for name in archive.namelist()}
    assert sorted(members) == ["jpg", "pdf", "png"]
    assert_metadata_free(members["jpg"], photo, "jpeg")
    assert_metadata_free(members["png"], png, "png")
    assert members["pdf"] == PDF


async def test_collection_without_images_is_not_rebuilt(client, store, monkeypatch):
    from app.services import image_sanitize

    async def never(*args, **kwargs):
        raise AssertionError("a ZIP with no image must not reach the image sandbox")

    monkeypatch.setattr(image_sanitize, "clean_image_for_egress", never)
    token, unit, me = await register(client, f"exifn-{uuid.uuid4().hex[:8]}@example.com")
    created = await client.post(
        f"/families/{unit}/collections",
        data={"member_id": me, "name": "Letters", "document_type": "other"},
        files=[("files", ("a.pdf", PDF, "application/pdf"))],
        headers=auth(token),
    )
    assert created.status_code == 201, created.text
    link = await client.post(
        f"/families/{unit}/collections/{created.json()['id']}/share-links",
        json={"expires_in_days": 7, "password_protect": False},
        headers=auth(token),
    )
    handle = await open_handle(client, "document", link_token(link.json()["url"]))
    response = await client.post("/capabilities/document/content", json={}, headers=_h(handle))
    assert response.status_code == 200, response.text
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert [archive.read(name) for name in archive.namelist()] == [PDF]


# --- public API download ---------------------------------------------------------------------


@pytest.mark.security_foundation
async def test_api_v1_photo_download_has_no_gps_exif(client, local_admission_evidence, request):
    token, unit, me = await register(client, f"exifv-{uuid.uuid4().hex[:8]}@example.com")
    photo, png = gps_jpeg(), xmp_png()
    jpg_id = await _upload(client, token, unit, me, "photo.jpg", photo, "image/jpeg")
    png_id = await _upload(client, token, unit, me, "screen.png", png, "image/png")
    pdf_id = await _upload(client, token, unit, me, "letter.pdf", PDF, "application/pdf")
    pat = await _pat(client, token)

    for doc_id, original, fmt in ((jpg_id, photo, "jpeg"), (png_id, png, "png")):
        response = await client.get(f"/api/v1/documents/{doc_id}/content", headers=auth(pat))
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["content-disposition"].startswith("attachment")
        assert_metadata_free(response.content, original, fmt)
    assert_strip_admitted(
        local_admission_evidence, request, "GET", "/api/v1/documents/{document_id}/content"
    )
    pdf = await client.get(f"/api/v1/documents/{pdf_id}/content", headers=auth(pat))
    assert pdf.status_code == 200 and pdf.content == PDF


# --- the copy a device seals for a link --------------------------------------------------------


async def _for_sharing(client, case: dict):
    """What a device downloads before it seals the file for a link (ADR-0061)."""
    return await client.get(
        f"/families/{case['unit']}/documents/{case['doc']}/content",
        params={"for_sharing": "true"},
        headers=auth(case["token"]),
    )


async def _stored(client, name: str, data: bytes, mime: str) -> dict:
    token, unit, me = await register(client, f"exifs-{uuid.uuid4().hex[:8]}@example.com")
    doc = await _upload(client, token, unit, me, name, data, mime)
    return {"token": token, "unit": unit, "doc": doc}


@pytest.mark.security_foundation
async def test_the_bytes_a_device_seals_have_no_gps_exif(client, local_admission_evidence, request):
    """The server cannot clean a copy it cannot open, so the device asks for clean bytes."""
    path = "/families/{family_id}/documents/{document_id}/content"
    for name, original, mime, fmt in (
        ("photo.jpg", gps_jpeg(), "image/jpeg", "jpeg"),
        ("screen.png", xmp_png(), "image/png", "png"),
    ):
        response = await _for_sharing(client, await _stored(client, name, original, mime))
        assert response.status_code == 200, response.text
        assert_metadata_free(response.content, original, fmt)
    assert_strip_admitted(local_admission_evidence, request, "GET", path)
    heic = await _for_sharing(client, await _stored(client, "p.heic", PHONE_HEIC, "image/heic"))
    assert heic.status_code == 200, heic.text
    assert_heic_metadata_free(heic.content)
    pdf = await _for_sharing(client, await _stored(client, "a.pdf", PDF, "application/pdf"))
    assert pdf.status_code == 200 and pdf.content == PDF


async def test_a_device_is_never_handed_a_photo_that_could_not_be_cleaned(
    client, store, monkeypatch
):
    from app.services import image_sanitize
    from parser_runner.contract import ParserCode, ParserFailure

    broken = await _stored(client, "photo.heic", BROKEN_HEIC, "application/octet-stream")
    refused = await _for_sharing(client, broken)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "image_metadata_unremovable"
    assert b"GPS-in-here" not in refused.content

    def busy(*args, **kwargs):
        raise ParserFailure(ParserCode.parser_busy)

    monkeypatch.setattr(image_sanitize, "strip_header", busy)
    later = await _for_sharing(client, await _stored(client, "a.jpg", gps_jpeg(), "image/jpeg"))
    assert later.status_code == 503 and later.headers["retry-after"] == "1"
    assert MAKE.encode() not in later.content


# --- fail closed -----------------------------------------------------------------------------


async def test_uncleanable_image_is_never_served(client, store):
    """A HEIC the cleaner cannot read is refused, not passed on."""
    case = await _shared(client, "photo.heic", BROKEN_HEIC, "application/octet-stream")
    shared = await _share_content(client, case)
    assert shared.status_code == 404, shared.text
    assert shared.headers["cache-control"] == "no-store"
    assert b"GPS-in-here" not in shared.content and b"ftyp" not in shared.content

    pat = await _pat(client, case["token"])
    api = await client.get(f"/api/v1/documents/{case['doc']}/content", headers=auth(pat))
    assert api.status_code == 409, api.text
    assert api.json()["error"]["message"] == "image_metadata_unremovable"
    assert b"GPS-in-here" not in api.content


async def test_image_the_sandbox_cannot_clean_is_refused(client, store, monkeypatch):
    from app.services import image_worker

    original = gps_jpeg()
    case = await _shared(client, "photo.jpg", original, "image/jpeg")
    pat = await _pat(client, case["token"])

    def broken(data: bytes, image_format: str):
        raise ValueError("decoder refused")

    monkeypatch.setattr(image_worker, "_strip", broken)
    shared = await _share_content(client, case)
    assert shared.status_code == 404, shared.text
    assert MAKE.encode() not in shared.content
    api = await client.get(f"/api/v1/documents/{case['doc']}/content", headers=auth(pat))
    assert api.status_code == 409, api.text
    assert MAKE.encode() not in api.content


async def test_decoder_handing_back_the_original_is_refused(client, store, monkeypatch):
    """A decoder that returns the original bytes is caught by the structural check on its
    output: nothing is served."""
    from app.services import image_worker

    original = gps_jpeg()
    case = await _shared(client, "photo.jpg", original, "image/jpeg")
    pat = await _pat(client, case["token"])
    monkeypatch.setattr(image_worker, "_strip", lambda data, image_format: (data, 64, 32))

    shared = await _share_content(client, case)
    assert shared.status_code == 404, shared.text
    assert MAKE.encode() not in shared.content
    api = await client.get(f"/api/v1/documents/{case['doc']}/content", headers=auth(pat))
    assert api.status_code == 409, api.text
    assert MAKE.encode() not in api.content


@pytest.mark.parametrize("fmt", ["jpeg", "png", "heif"])
async def test_parent_rejects_a_reply_that_still_carries_metadata(fmt):
    """A compromised child skips its own encoder check; the parent's reader still refuses."""
    from uuid import UUID

    from parser_runner.contract import FrameReader, ParserFailure, frame, metadata, read_result
    from parser_runner.file_previews import strip_header

    original = {"jpeg": gps_jpeg(), "png": xmp_png(), "heif": PHONE_HEIC}[fmt]
    header = strip_header(UUID(int=9), fmt)
    meta = {"type": "preview", "version": 1, "size": len(original)}
    meta |= {"width": 64, "height": 32, "skipped": None}
    wire = frame(metadata(meta)) + frame(original) + frame(metadata({"type": "success"}))

    async def source():
        yield wire

    with pytest.raises(ParserFailure):
        await read_result(FrameReader(source(), total_max=header.limits.result_bytes), header)


async def test_busy_sandbox_is_a_retryable_refusal(client, store, monkeypatch):
    from app.services import image_sanitize
    from parser_runner.contract import ParserCode, ParserFailure

    original = gps_jpeg()
    case = await _shared(client, "photo.jpg", original, "image/jpeg")
    pat = await _pat(client, case["token"])

    def busy(*args, **kwargs):
        raise ParserFailure(ParserCode.parser_busy)

    monkeypatch.setattr(image_sanitize, "strip_header", busy)
    shared = await _share_content(client, case)
    assert shared.status_code == 503, shared.text
    assert shared.headers["retry-after"] == "1"
    assert MAKE.encode() not in shared.content
    api = await client.get(f"/api/v1/documents/{case['doc']}/content", headers=auth(pat))
    assert api.status_code == 503, api.text
    assert api.headers["retry-after"] == "1"
    assert MAKE.encode() not in api.content


async def test_uncleanable_collection_slice_refuses_the_whole_zip(client, store):
    token, unit, me = await register(client, f"exifh-{uuid.uuid4().hex[:8]}@example.com")
    created = await client.post(
        f"/families/{unit}/collections",
        data={"member_id": me, "name": "Visit", "document_type": "other"},
        files=[
            ("files", ("a.pdf", PDF, "application/pdf")),
            ("files", ("b.heic", BROKEN_HEIC, "application/octet-stream")),
        ],
        headers=auth(token),
    )
    assert created.status_code == 201, created.text
    link = await client.post(
        f"/families/{unit}/collections/{created.json()['id']}/share-links",
        json={"expires_in_days": 7, "password_protect": False},
        headers=auth(token),
    )
    handle = await open_handle(client, "document", link_token(link.json()["url"]))
    response = await client.post("/capabilities/document/content", json={}, headers=_h(handle))
    assert response.status_code == 404, response.text
    assert b"PK" not in response.content[:2]
    assert b"GPS-in-here" not in response.content


# --- the pure pieces -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "head,expected",
    [
        (b"\xff\xd8\xff\xe1", "jpeg"),
        (b"\x89PNG\r\n\x1a\n", "png"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "webp"),
        (b"GIF89a", "gif"),
        (b"II*\x00", "tiff"),
        (BROKEN_HEIC, "heif"),
        (PDF, None),
        (b"BMI report for 2026, nothing more", None),
        # A DICOM file may carry a TIFF header in its preamble: it is DICOM, not a photo.
        (b"II*\x00" + b"\x00" * 124 + b"DICM", None),
    ],
)
def test_image_format_sniff(head, expected):
    from parser_runner.file_previews import image_format

    assert image_format(head) == expected


@pytest.mark.parametrize(
    "fmt,data",
    [("jpeg", gps_jpeg()), ("png", xmp_png()), ("heif", PHONE_HEIC)],
)
def test_metadata_walker_rejects_the_originals(fmt, data):
    from parser_runner.file_previews import metadata_free

    assert not metadata_free(data, fmt)


@pytest.mark.parametrize("fmt", ["jpeg", "png", "webp", "gif", "bmp", "tiff"])
def test_worker_strips_every_supported_format_at_full_resolution(fmt):
    from app.services.image_worker import _strip
    from parser_runner.file_previews import metadata_free

    pil = {"jpeg": "JPEG", "tiff": "TIFF"}.get(fmt, fmt.upper())
    image = Image.new("RGB" if fmt != "gif" else "P", (37, 23), 5)
    exif = Image.Exif()
    exif[0x010F] = MAKE
    kwargs = {"exif": exif} if fmt in ("jpeg", "png", "webp") else {}
    if fmt == "gif":
        kwargs = {"comment": MAKE.encode()}
    if fmt == "tiff":
        kwargs = {"tiffinfo": {271: MAKE, 700: XMP.encode()}}
    buffer = io.BytesIO()
    image.save(buffer, format=pil, **kwargs)
    data, width, height = _strip(buffer.getvalue(), fmt)
    assert (width, height) == (37, 23)
    assert Image.open(io.BytesIO(data)).format == pil
    assert MAKE.encode() not in data
    assert metadata_free(data, fmt)


@pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
def test_worker_refuses_a_picture_over_the_pixel_ceiling():
    from app.services.image_worker import _strip

    with pytest.raises(ValueError, match="too large to decode"):
        _strip(gps_jpeg(8192, 6352), "jpeg")  # 52.04 million


def test_worker_refuses_an_animation():
    from app.services.image_worker import _strip

    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(
        buffer, format="GIF", save_all=True, append_images=[Image.new("RGB", (4, 4), "blue")]
    )
    with pytest.raises(ValueError):
        _strip(buffer.getvalue(), "gif")


@pytest.mark.parametrize(
    "options",
    [{"format": "avif"}, {"format": "jpeg", "max_px": 1}, {}, {"format": 1}],
)
def test_strip_request_options_are_closed(options):
    from uuid import UUID

    from parser_runner.contract import JobHeader, Operation, ParserFailure
    from parser_runner.file_previews import strip_header

    header = strip_header(UUID(int=7), "jpeg")
    with pytest.raises(ParserFailure):
        JobHeader(
            family_id=header.family_id,
            operation=Operation.image_strip,
            algorithm_options=options,
            limits=header.limits,
        )
