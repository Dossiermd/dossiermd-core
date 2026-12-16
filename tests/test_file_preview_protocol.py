"""Bounded binary image results: hostile peers cannot smuggle metadata or partial success."""

from uuid import UUID

import pytest

from parser_runner.contract import FrameReader, ParserFailure, frame, metadata, read_result
from tests.file_safety_helpers import CORPUS

pytestmark = pytest.mark.security_foundation

FAMILY = UUID(int=26)


def header(operation="dicom_preview", count=1, **kwargs):
    from parser_runner.file_previews import preview_header

    return preview_header(FAMILY, operation, count=count, **kwargs)


async def decode(raw, h):
    async def source():
        for start in range(0, len(raw), 19):
            yield raw[start : start + 19]

    return await read_result(FrameReader(source(), total_max=h.limits.result_bytes), h)


@pytest.mark.parametrize("operation", ["image_sanitize", "dicom_preview"])
async def test_preview_binary_round_trip_requires_terminal_success(operation):
    from parser_runner.file_previews import PreviewResult, SanitizedImage, encode_previews

    h = header(operation)
    value = (
        SanitizedImage((CORPUS / "control.jpg").read_bytes(), 3, 2)
        if operation == "image_sanitize"
        else PreviewResult((CORPUS / "control.png").read_bytes(), 3, 2)
    )
    wire = b"".join(encode_previews([value], h))
    assert await decode(wire, h) == (value,)
    for damaged in [wire[:-1], wire[: -len(frame(metadata({"type": "success"})))], wire + b"x"]:
        with pytest.raises(ParserFailure):
            await decode(damaged, h)


@pytest.mark.parametrize(
    "change",
    [
        {"width": True},
        {"width": 0},
        {"height": 1025},
        {"size": 4 * 1024**2 + 1},
        {"skipped": "private-input-uid"},
        {"extra": "private"},
        {"version": 2},
        {"width": 1e300},
        {"size": -1},
        {"height": []},
    ],
)
async def test_preview_metadata_rejected_before_payload_read(change):
    h = header()
    meta = {"type": "preview", "version": 1, "size": 30, "width": 3, "height": 2, "skipped": None}
    meta.update(change)
    with pytest.raises(ParserFailure):
        await decode(frame(metadata(meta)), h)


@pytest.mark.parametrize(
    "kwargs", [{"max_px": 1025}, {"max_px": True}, {"timeout": 121}, {"count": 33}]
)
def test_preview_request_bounds(kwargs):
    with pytest.raises(ParserFailure):
        header(**kwargs)


async def test_preview_output_budget_is_framed_and_tail_is_fixed():
    from dataclasses import replace

    from parser_runner.file_previews import PreviewResult, encode_previews

    h = header(count=2)
    png = (CORPUS / "control.png").read_bytes()
    h = replace(h, limits=replace(h.limits, result_bytes=300))
    wire = b"".join(encode_previews([PreviewResult(png, 3, 2)] * 2, h))
    assert len(wire) <= 300
    results = await decode(wire, h)
    assert results[-1].skipped == "preview output limit reached"


async def test_missing_remote_image_runner_never_decodes_locally(
    refusing_parser_client, monkeypatch
):
    from app.services.image_sanitize import sanitize_image_sandboxed_async

    def forbidden(*args, **kwargs):
        raise AssertionError("local_image_decoder_called")

    monkeypatch.setattr("app.services.image_worker._sanitize", forbidden)
    assert (
        await sanitize_image_sandboxed_async(
            (CORPUS / "control.jpg").read_bytes(), family_id=FAMILY
        )
        is None
    )


async def test_missing_remote_dicom_runner_never_decodes_locally(
    refusing_parser_client, monkeypatch
):
    from app.export.dicom_preview import rasterize_dicom_batch_sandboxed
    from tests.dicom_fixture import build_slice

    def forbidden(*args, **kwargs):
        raise AssertionError("local_dicom_decoder_called")

    monkeypatch.setattr("app.export.dicom_preview_worker._render", forbidden)
    results = await rasterize_dicom_batch_sandboxed([build_slice(8, 8, 0, 1)], family_id=FAMILY)
    assert results[0].png is None
    assert results[0].skipped == "preview rendering is unavailable"


async def test_dicom_batch_splits_before_runner_admission(configured_parser_client):
    from app.export.dicom_preview import rasterize_dicom_batch_sandboxed
    from tests.dicom_fixture import build_slice

    results = await rasterize_dicom_batch_sandboxed(
        [build_slice(8, 8, 0, 1)] * 33, family_id=FAMILY
    )
    assert len(results) == 33
    assert all(result.png for result in results), [result.skipped for result in results]


async def test_preview_source_cap_precedes_admission(refusing_parser_client):
    from app.export.dicom_preview import rasterize_dicom_batch_sandboxed
    from app.services.image_sanitize import sanitize_image_sandboxed_async

    assert await sanitize_image_sandboxed_async(b"x" * (5 * 1024**2 + 1), family_id=FAMILY) is None
    results = await rasterize_dicom_batch_sandboxed([b"x" * (25 * 1024**2 + 1)], family_id=FAMILY)
    assert results[0].skipped == "file larger than 25 MB"


@pytest.mark.parametrize(
    "case,reason",
    [
        ("image_bomb", "image cannot be sanitized"),
        ("dicom_bomb", "image larger than 25 megapixels"),
        ("dicom_samples", "invalid samples per pixel"),
        ("dicom_zero", "invalid image dimensions"),
    ],
)
async def test_preview_decoder_guards(configured_parser_client, case, reason):
    from parser_runner.contract import UploadPart
    from tests.file_safety_helpers import preview_input

    operation = "image_sanitize" if case.startswith("image_") else "dicom_preview"
    h = header(operation)
    async with configured_parser_client.reserve(h, wait=False) as reservation:
        results = await reservation.execute(
            (UploadPart(preview_input(case), "application/octet-stream", "synthetic.bin"),)
        )
    assert results[0].skipped == reason


@pytest.mark.parametrize(
    "case", ["image_orientation", "dicom_multiframe", "dicom_mono1", "dicom_color"]
)
async def test_preview_clinical_compatibility(configured_parser_client, case):
    import io

    from PIL import Image

    from parser_runner.contract import UploadPart
    from tests.file_safety_helpers import preview_input

    operation = "image_sanitize" if case.startswith("image_") else "dicom_preview"
    h = header(operation)
    async with configured_parser_client.reserve(h, wait=False) as reservation:
        results = await reservation.execute(
            (UploadPart(preview_input(case), "application/octet-stream", "synthetic.bin"),)
        )
    result = results[0]
    with Image.open(
        io.BytesIO(result.jpeg if operation == "image_sanitize" else result.png)
    ) as out:
        if case == "image_orientation":
            assert out.size == (20, 40)
            assert not out.getexif()
        elif case == "dicom_multiframe":
            assert out.getpixel((0, 0)) == 0 and out.getpixel((7, 7)) == 63
        elif case == "dicom_mono1":
            assert out.getpixel((0, 0)) == 255 and out.getpixel((7, 7)) == 192
        else:
            assert out.getpixel((0, 0)) == (32, 64, 96)


async def test_preview_declared_total_rejected_before_retaining_payload():
    from dataclasses import replace

    from parser_runner.file_previews import PreviewResult, encode_previews

    h = header(count=2)
    png = (CORPUS / "control.png").read_bytes()
    wire = b"".join(encode_previews([PreviewResult(png, 3, 2)] * 2, h))
    small = replace(h, limits=replace(h.limits, result_bytes=len(wire) - 1))

    async def source():
        yield wire

    with pytest.raises(ParserFailure):
        await read_result(FrameReader(source()), small)


@pytest.mark.parametrize("excess", [0, 1])
async def test_preview_payload_total_is_separate_from_framing(excess):
    from dataclasses import replace

    from parser_runner.file_previews import PreviewResult, encode_previews

    png = (CORPUS / "control.png").read_bytes()
    h = header(count=2)
    values = [PreviewResult(png, 3, 2)] * 2
    unrestricted = b"".join(encode_previews(values, h))
    bounded = replace(h, limits=replace(h.limits, output_total_bytes=2 * len(png) - excess))
    if excess:
        with pytest.raises(ParserFailure):
            await decode(unrestricted, bounded)
    else:
        assert await decode(unrestricted, bounded) == tuple(values)
    wire = b"".join(encode_previews(values, bounded))
    results = await decode(wire, bounded)
    assert results[0] == values[0]
    assert results[1] == (
        values[1] if not excess else PreviewResult(skipped="preview output limit reached")
    )


async def test_oversized_preview_source_is_not_reloaded(refusing_parser_client):
    import io
    import zipfile

    from app.export.dicom_preview import MAX_SOURCE_BYTES
    from app.export.portable import _PreparedArchiveFiles
    from app.services.zip_build import AsyncZipWriter, zip_build_slot
    from tests.file_safety_helpers import FILE_ID

    class RecordingSpool(io.BytesIO):
        def read(self, size=-1):
            assert 0 <= size <= 1 << 20, "oversized source loaded for preview"
            return super().read(size)

    original = (CORPUS / "control.dcm").read_bytes().ljust(MAX_SOURCE_BYTES + 1, b"\0")
    staged = _PreparedArchiveFiles()
    staged.spool.close()
    staged.spool = RecordingSpool()
    staged.write_path("documents/control.dcm", original)
    staged.preview_jobs.append((FILE_ID, "documents/control.dcm"))
    previews = {}
    try:
        async with zip_build_slot(FAMILY, family_engine=None) as slot:
            writer = AsyncZipWriter(slot, spool=io.BytesIO())
            await staged.emit(writer, previews, family_id=FAMILY)
            output = await writer.finish()
        with zipfile.ZipFile(output) as archive:
            assert archive.read("documents/control.dcm") == original
        assert previews[str(FILE_ID)] == {"skipped": "file larger than 25 MB"}
    finally:
        staged.close()
